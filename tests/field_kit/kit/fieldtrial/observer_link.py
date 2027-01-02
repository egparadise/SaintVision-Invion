"""S16 관측 수신부. PC5의 예약 작업 SaintVisionObserverLink가 Local Service로 돌린다. 화면(NB-199)과 열쇠, 포트, 계정이 다르다.

127.0.0.1:18444의 HTTPS로 노드 목록 GET 한 경로만 받아, 전용 SSH 통로(127.0.0.1:18082)로 PC3의 127.0.0.1:8080에 넘긴다.
통로가 끊기면 다시 잇고, 끊긴 때와 이은 때를 state\\<시작 시각>.jsonl에 적는다. 그동안의 요청은 502로 답한다. 관측기가 그대로 판정한다.
토큰과 요청, 응답의 내용은 어디에도 적지 않는다.
"""
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

HOST, PORT, TUNNEL = "127.0.0.1", 18444, 18082
ORIGIN = f"https://{HOST}:{PORT}"
LIMIT = 26 * 3600                 # PC3의 sv-screen watch와 같다
MOST = 1_048_577                  # 관측기가 읽는 만큼만
RETRY, DENIED = 3, 30             # 초. 거절된 뒤에는 천천히 한다. 잦은 거절은 PC3가 이 PC의 다른 접속까지 막게 한다
TOKEN = re.compile(r"Bearer [A-Za-z0-9._~+/-]{1,8192}=*\Z")


def need(ok, text):
    if not ok:
        raise ValueError(text)


def utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Log:
    """One line per event. Fixed words and numbers only."""

    def __init__(self, folder):
        self.path = folder / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".jsonl")
        self.file, self.lock = self.path.open("x", encoding="ascii", newline="\n"), threading.Lock()

    def __call__(self, event, **numbers):
        with self.lock:
            self.file.write(json.dumps(dict(utc=utc(), event=event, **numbers)) + "\n")
            self.file.flush()
            os.fsync(self.file.fileno())


class Way:
    """Keeps the one SSH forward alive. `up` is set only while our own ssh holds the forward."""

    def __init__(self, command, log, retry=RETRY, denied=DENIED):
        self.command, self.log, self.retry, self.slow = command, log, retry, denied
        self.up, self.done, self.child = threading.Event(), threading.Event(), None

    def once(self):
        """One connection from start to end. Returns why it ended."""
        why = "failed"
        self.child = child = subprocess.Popen(self.command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            forward = False
            for raw in child.stderr:          # ssh -v. Read for three fixed phrases and never kept
                if b"Local forwarding listening on" in raw:
                    forward = True
                elif b"Permission denied" in raw:
                    why = "denied"
                elif b"Entering interactive session" in raw and forward:
                    why = "dropped"
                    self.log("up")
                    self.up.set()
                if self.done.is_set():
                    break
        finally:
            self.up.clear()
            if child.poll() is None:
                child.kill()
            child.wait()
        return why

    def run(self):
        last, failures, since = None, 0, time.monotonic()
        while not self.done.is_set():
            try:
                why = self.once()
            except OSError:
                why = "failed"
            if self.done.is_set():
                return
            failures = 0 if why == "dropped" else failures + 1
            if why != last or why == "dropped" or failures % 20 == 0:      # a long outage is not one line every three seconds
                self.log("down", why=why, tries=failures)
            last = why
            self.done.wait(self.slow if why == "denied" else self.retry)

    def stop(self):
        self.done.set()
        child = self.child
        if child and child.poll() is None:
            child.kill()


class Gate(BaseHTTPRequestHandler):
    protocol_version, timeout = "HTTP/1.1", 5
    server_version, sys_version = "link", ""

    def setup(self):
        # The handshake runs here, in this connection's own thread, so a silent client delays nobody else
        self.request.settimeout(self.timeout)
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def finish(self):
        try:
            super().finish()
        finally:
            self.request.close()          # the TLS socket made in setup. The server itself only knows the one below it

    def log_message(self, *args):
        pass

    def answer(self, code, body=b"", kind=None):
        self.send_response_only(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if kind:
            self.send_header("Content-Type", kind)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.answer(501 if code == 501 else 400)

    def do_GET(self):
        if self.headers.get_all("Host") != [f"{HOST}:{PORT}"]:
            return self.answer(403)
        if self.requestline.split()[1] != self.server.path:      # as received: self.path has leading slashes folded
            return self.answer(404)
        if self.headers.get("Transfer-Encoding") is not None or self.headers.get("Content-Length", "0") != "0":
            return self.answer(400)
        token = self.headers.get_all("Authorization") or []
        if len(token) != 1 or not TOKEN.match(token[0]):
            return self.answer(401)
        if not self.server.way.up.is_set():
            return self.answer(502)
        back = http.client.HTTPConnection(HOST, TUNNEL, timeout=3)
        try:
            back.request("GET", self.path, headers={"Authorization": token[0], "Accept": "application/json", "Connection": "close"})
            got = back.getresponse()
            body, status = got.read(MOST), got.status
        except (OSError, http.client.HTTPException):
            return self.answer(502)
        finally:
            back.close()
        self.answer(status if 200 <= status < 600 and status not in (204, 304) else 502, body, "application/json")

    def refuse(self):
        self.answer(405)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_CONNECT = do_TRACE = refuse


class Server(ThreadingHTTPServer):
    allow_reuse_address = allow_reuse_port = False
    daemon_threads = True

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.socket.bind(self.server_address)
        self.server_name, self.server_port = HOST, self.server_address[1]

    def handle_error(self, request, client_address):
        pass


def server(path, way, chain, key, port=PORT):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(chain, key)
    made = Server((HOST, port), Gate)
    made.tls, made.path, made.way = context, path, way
    return made


def command(ssh, home, pc3, null):
    return [str(ssh), "-v", "-F", null, "-4", "-NT", "-i", str(home / "link.identity"), *(x for o in (
        "HostKeyAlias=sv-screen-pc3", "IdentitiesOnly=yes", "IdentityAgent=none", "BatchMode=yes", "StrictHostKeyChecking=yes",
        f'UserKnownHostsFile="{home / "known_hosts"}"', "GlobalKnownHostsFile=none", "ServerAliveInterval=5", "ServerAliveCountMax=2",
        "ConnectTimeout=8", "ExitOnForwardFailure=yes") for x in ("-o", o)),
        "-L", f"{HOST}:{TUNNEL}:127.0.0.1:8080", "sv-screen@" + pc3]


def settings(home, reader):
    """The project comes from the observer's own file, so the two can never point at different ones."""
    pc3 = ipaddress.IPv4Address((home / "pc3").read_text("ascii").strip())
    need(pc3.is_private and not pc3.is_loopback, "address")
    given = json.loads(reader.read_text("utf-8"))
    need(given["apiBaseUrl"] == ORIGIN, "apiBaseUrl")
    need(re.fullmatch(r"prj_[0-9A-HJKMNP-TV-Z]{26}", given["projectId"]), "projectId")
    return str(pc3), f"/v1/projects/{given['projectId']}/nodes"


def kill_with_me():
    """ssh belongs to a job that ends with this process, however it ends."""
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    job = k.CreateJobObjectW(None, None)
    limits = ctypes.create_string_buffer(144)
    ctypes.c_uint.from_buffer(limits, 16).value = 0x2000
    need(job and k.SetInformationJobObject(w.HANDLE(job), 9, limits, len(limits)) and
         k.AssignProcessToJobObject(w.HANDLE(job), w.HANDLE(-1)), "job")


def serve(home, reader, ssh, null, limit=LIMIT, clock=time.monotonic, **pace):
    pc3, path = settings(home, reader)
    log = Log(home / "state")
    way = Way(command(ssh, home, pc3, null), log, **pace)
    try:
        gate = server(path, way, home / "gate.pem", home / "gate.key")
    except OSError:
        log("stop", why="port")
        return 2
    log("start")
    end = clock() + limit
    threads = [threading.Thread(target=way.run, daemon=True), threading.Thread(target=gate.serve_forever, daemon=True)]
    for t in threads:
        t.start()
    try:
        while clock() < end and all(t.is_alive() for t in threads):
            time.sleep(1)
    finally:
        why = "limit" if clock() >= end else "ended"
        way.stop()
        gate.shutdown()
        gate.server_close()
        log("stop", why=why)
    return 0 if why == "limit" else 1


def main():
    need(os.name == "nt" and sys.argv[1:] == [], "use")
    data = Path(os.environ["ProgramData"])
    home = data / "SaintVisionObserverLink"
    need(Path(__file__).resolve().parent == home, "location")
    kill_with_me()
    return serve(home, data / "SaintVisionObserver" / "reader.json", Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe", "none")


if __name__ == "__main__":
    with contextlib.suppress(AttributeError, OSError):
        sys.stdout = sys.stderr = open(os.devnull, "w")
    try:
        sys.exit(main())
    except Exception:
        sys.exit(2)
