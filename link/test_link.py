"""The receiver with a stand-in ssh. Runs on Linux and Windows. Real ssh, sshd and the 26 hour key are in way_test.py."""
import contextlib
import datetime
import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import observer_link as link

PROJECT = "prj_" + "0" * 25 + "1"
PATH = f"/v1/projects/{PROJECT}/nodes"
TOKEN = "Bearer SECRET-token_1.x"
GOOD = {"Authorization": TOKEN, "Accept": "application/json"}
# stand-in ssh: says what ssh -v says, forwards nothing (the far end listens on the tunnel's port itself)
FAKE = """import sys, time
from pathlib import Path
mode = Path(sys.argv[1]).read_text()
if mode == 'denied': sys.stderr.write('sv-screen@host: Permission denied (publickey).\\n'); sys.exit(255)
if mode == 'busy': sys.stderr.write('bind [127.0.0.1]:18082: Address already in use\\ndebug1: Entering interactive session.\\n'); sys.exit(255)
if mode == 'lost': sys.exit(255)
sys.stderr.write('debug1: Local forwarding listening on 127.0.0.1 port 18082.\\ndebug1: Entering interactive session.\\n'); sys.stderr.flush()
while Path(sys.argv[1]).read_text() == mode: time.sleep(.05)
sys.exit(255)
"""


class Far(BaseHTTPRequestHandler):
    seen, reply = [], (200, b'{"items":[]}')

    def do_GET(self):
        Far.seen.append((self.path, dict(self.headers)))
        self.send_response(self.reply[0])
        self.send_header("Content-Length", str(len(self.reply[1])))
        self.end_headers()
        self.wfile.write(self.reply[1])

    def log_message(self, *a):
        pass


def until(ok, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ok():
            return True
        time.sleep(.05)
    return False


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keep = contextlib.ExitStack()
        cls.home = Path(cls.keep.enter_context(tempfile.TemporaryDirectory()))
        (cls.home / "state").mkdir()
        (cls.home / "pc3").write_text("10.1.2.3\n")
        cls.reader = cls.home / "reader.json"
        cls.reader.write_text(json.dumps({"apiBaseUrl": link.ORIGIN, "projectId": PROJECT}))
        for source, name in zip(sys.argv_keys, ("gate.pem", "gate.key")):
            (cls.home / name).write_bytes(Path(source).read_bytes())
        (cls.home / "fake.py").write_text(FAKE)
        cls.mode = cls.home / "mode"
        cls.mode.write_text("up")
        cls.command, link.command = link.command, lambda *a: [sys.executable, "-I", str(cls.home / "fake.py"), str(cls.mode)]
        cls.far = ThreadingHTTPServer(("127.0.0.1", link.TUNNEL), Far)
        threading.Thread(target=cls.far.serve_forever, daemon=True).start()
        cls.now, cls.code = [0.0], []
        cls.main = threading.Thread(target=lambda: cls.code.append(link.serve(cls.home, cls.reader, "", "", clock=lambda: cls.now[0], retry=.2, denied=1)), daemon=True)
        cls.main.start()
        assert until(lambda: "up" in cls.events())

    @classmethod
    def lines(cls):
        return [json.loads(x) for p in sorted((cls.home / "state").glob("*.jsonl")) for x in p.read_text().splitlines()]

    @classmethod
    def events(cls):
        return [x["event"] for x in cls.lines()]

    def ask(self, method="GET", path=PATH, headers=GOOD, context=None, body=None):
        c = http.client.HTTPSConnection("127.0.0.1", link.PORT, timeout=8, context=context or ssl.create_default_context(cafile=self.home / "gate.pem"))
        try:
            c.request(method, path, headers=headers, body=body)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()


class Link(Base):
    def setUp(self):
        Far.seen, Far.reply = [], (200, b'{"items":[]}')
        self.mode.write_text("up")
        self.assertTrue(until(lambda: self.events()[-1] == "up"))

    def test_1_the_one_path(self):
        self.assertEqual(self.ask(), (200, b'{"items":[]}'))
        path, headers = Far.seen[0]
        self.assertEqual((path, headers["Authorization"], headers["Host"]), (PATH, TOKEN, f"127.0.0.1:{link.TUNNEL}"))
        self.assertEqual(set(headers) - {"Accept-Encoding"}, {"Authorization", "Accept", "Connection", "Host"})
        for code in (401, 403, 500):
            Far.reply = (code, b"{}")
            self.assertEqual(self.ask()[0], code)

    def test_2_refusals_never_reach_pc3(self):
        for path in ("/", PATH + "/", PATH + "?a=1", PATH + "/nod_1", "/v1/projects", PATH.replace("1/", "2/"), "/v1/projects/" + PROJECT, PATH.replace("/nodes", "/%6eodes"), "//" + PATH[1:], "/x/.." + PATH, "https://127.0.0.1:18444" + PATH):
            self.assertEqual(self.ask(path=path)[0], 404, path)
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"):
            self.assertEqual(self.ask(method)[0], 405, method)
        self.assertEqual(self.ask("BREW")[0], 501)
        for host in ("localhost:18444", "127.0.0.1", "example.com", "127.0.0.1:18443"):
            self.assertEqual(self.ask(headers={**GOOD, "Host": host})[0], 403, host)
        for token in ("", "Basic YTpi", "Bearer ", "Bearer a b", "bearer x", "Bearer " + "a" * 9000):
            self.assertEqual(self.ask(headers={"Authorization": token})[0], 401, token[:20])
        self.assertEqual(self.ask(headers={"Accept": "*/*"})[0], 401)
        self.assertEqual(self.ask(body=b"x")[0], 400)
        self.assertEqual(self.ask(headers={**GOOD, "Transfer-Encoding": "chunked"})[0], 400)
        self.assertEqual(Far.seen, [])

    def raw(self, text):
        context = ssl.create_default_context(cafile=self.home / "gate.pem")
        with socket.create_connection(("127.0.0.1", link.PORT), timeout=8) as s, context.wrap_socket(s, server_hostname="127.0.0.1") as t:
            t.sendall(text.encode("latin1"))
            out = b""
            with contextlib.suppress(OSError):
                while part := t.recv(9999):
                    out += part
            return out

    def test_3_odd_bytes(self):
        host, auth = f"Host: 127.0.0.1:{link.PORT}\r\n", f"Authorization: {TOKEN}\r\n"
        for name, text in (("host twice", f"GET {PATH} HTTP/1.1\r\n{host}{host}{auth}\r\n"), ("token twice", f"GET {PATH} HTTP/1.1\r\n{host}{auth}{auth}\r\n"), ("no host", f"GET {PATH} HTTP/1.1\r\n{auth}\r\n"), ("junk", "\x00\x01\r\n\r\n")):
            self.assertNotIn(b" 200 ", self.raw(text)[:20], name)
        # one connection carries one request: a second one behind it is never read
        self.assertEqual(self.raw((f"GET {PATH} HTTP/1.1\r\n{host}{auth}\r\n") * 2).count(b"HTTP/1.1 "), 1)
        self.assertEqual(len(Far.seen), 1)

    def test_4_the_certificate_is_checked(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.ask(context=ssl.create_default_context())
        with self.assertRaises(ssl.SSLCertVerificationError), socket.create_connection(("127.0.0.1", link.PORT)) as s:
            ssl.create_default_context(cafile=self.home / "gate.pem").wrap_socket(s, server_hostname="localhost")

    def test_5_a_silent_client_delays_nobody(self):
        held = [socket.create_connection(("127.0.0.1", link.PORT)) for _ in range(20)]
        began = time.monotonic()
        self.assertEqual(self.ask()[0], 200)
        self.assertLess(time.monotonic() - began, 2)
        for s in held:
            s.close()

    def test_6_loss_is_answered_and_written_down(self):
        before = len(self.lines())
        self.mode.write_text("lost")
        self.assertTrue(until(lambda: self.events()[-1] == "down"))
        self.assertEqual(self.ask()[0], 502)
        self.assertEqual(Far.seen, [])
        time.sleep(1)
        self.mode.write_text("up")
        self.assertTrue(until(lambda: self.events()[-1] == "up"))
        self.assertEqual(self.ask()[0], 200)
        new = self.lines()[before:]
        self.assertEqual([(x["event"], x.get("why")) for x in new], [("down", "dropped"), ("down", "failed"), ("up", None)])
        for x in new:
            datetime.datetime.strptime(x["utc"], "%Y-%m-%dT%H:%M:%SZ")

    def test_7_refused_by_pc3_is_tried_slowly(self):
        before = len(self.lines())
        self.mode.write_text("denied")
        self.assertTrue(until(lambda: self.lines()[-1].get("why") == "denied"))
        self.mode.write_text("busy")
        self.assertTrue(until(lambda: self.lines()[-1].get("why") == "failed"))
        # somebody else holds the tunnel's port: our ssh never had it, so the token is never sent there
        self.assertEqual(self.ask()[0], 502)
        self.assertEqual(Far.seen, [])
        self.assertNotIn("up", [x["event"] for x in self.lines()[before:]])

    def test_8_far_end_dead_or_too_large(self):
        Far.reply = (200, b"x" * (link.MOST + 50))
        self.assertEqual(len(self.ask()[1]), link.MOST)
        Far.reply = (204, b"")
        self.assertEqual(self.ask()[0], 502)

    def test_9_the_end(self):
        again = link.serve(self.home, self.reader, "", "", clock=lambda: 0) if (time.sleep(1.1) or True) else None
        self.assertEqual(again, 2)      # a second one cannot take the port
        self.now[0] = link.LIMIT - 5
        time.sleep(2.5)
        self.assertEqual(self.ask()[0], 200)
        self.now[0] = link.LIMIT + 1
        self.main.join(10)
        self.assertEqual(self.code, [0])
        self.assertEqual(self.lines()[-1]["event"], "stop")
        self.assertIn({"event": "stop", "why": "limit"}, [{k: v for k, v in x.items() if k != "utc"} for x in self.lines()])
        with self.assertRaises(OSError):
            self.ask()
        text = "".join(p.read_text() for p in (self.home / "state").iterdir())
        self.assertNotIn("SECRET", text)
        self.assertNotIn("prj_", text)
        self.assertEqual({k for x in self.lines() for k in x}, {"utc", "event", "why", "tries"})


class Settings(unittest.TestCase):
    def test_refused_settings(self):
        with tempfile.TemporaryDirectory() as t:
            home, reader = Path(t), Path(t) / "reader.json"
            for pc3, base, project in (("127.0.0.1", link.ORIGIN, PROJECT), ("8.8.8.8", link.ORIGIN, PROJECT), ("10.1.1.1;x", link.ORIGIN, PROJECT), ("10.1.1.1", "https://127.0.0.1:18443", PROJECT), ("10.1.1.1", link.ORIGIN, "prj_../x")):
                (home / "pc3").write_text(pc3)
                reader.write_text(json.dumps({"apiBaseUrl": base, "projectId": project}))
                with self.assertRaises(ValueError):
                    link.settings(home, reader)

    def test_the_ssh_command(self):
        args = Base.command(Path("ssh"), Path("h"), "10.1.1.1", "none") if hasattr(Base, "command") else link.command(Path("ssh"), Path("h"), "10.1.1.1", "none")
        self.assertEqual(args[-3:], ["-L", "127.0.0.1:18082:127.0.0.1:8080", "sv-screen@10.1.1.1"])
        self.assertEqual(args.count("-L"), 1)
        for must in ("StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes", "BatchMode=yes", "IdentitiesOnly=yes"):
            self.assertIn(must, args)


if __name__ == "__main__":
    sys.argv_keys = sys.argv[1:3]
    del sys.argv[1:3]
    unittest.main(verbosity=2)
