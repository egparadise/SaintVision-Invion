"""Gateway measurement log: what it may contain, how it is mounted, how it rotates.

The static and fake-docker cases run anywhere. The container cases start the real pinned
Nginx with the real configuration against a TLS upstream; they run on hosted Linux CI.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import threading
import time
from uuid import uuid4

import pytest

from test_intranet_portal_deploy import get_git_bash, to_posix_path

ROOT = Path(__file__).resolve().parents[1]
PORTAL = ROOT / "deploy/intranet/portal"
NGINX_CONF = PORTAL / "nginx.conf"
UP, ROTATE = PORTAL / "portal-up.sh", PORTAL / "portal-rotate-access-log.sh"
FIELDS = {"schema", "endedAtEpoch", "requestSeconds", "requestId", "traceId", "traceOrigin", "upstreamTraceId",
          "method", "path", "status", "upstreamStatus", "upstreamSeconds", "completion"}
TRACE = "1234567890abcdef1234567890abcdef"
RUN = "/v1/projects/prj_01ARZ3NDEKTSV4RRFFQ69G5FAV/runs/run_01ARZ3NDEKTSV4RRFFQ69G5FAV"


def bash(script, **env):
    return subprocess.run([get_git_bash(), "-c", script], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env={**os.environ, **env}, timeout=90)


# ----------------------------------------------------------------- configuration


def map_pattern(source, target):
    body = re.search(r"map \$" + source + r" \$" + target + r" \{(.*?)\n    \}", NGINX_CONF.read_text("utf-8"), re.S)[1]
    return re.compile(re.search(r'"~(.+)" \$?\w+;', body)[1].replace("(?<sv_", "(?P<sv_"))


@pytest.mark.parametrize("path", [
    RUN, RUN + "/cancel", RUN + "/events", "/v1/health", "/v1/session", "/v1/workspaces/",
    "/v1/approvals/0b0e7a3c-7d0e-4c55-9a55-1f2d3c4b5a69:decide", "/v1/models/mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV/versions/3",
])
def test_product_paths_are_logged_verbatim(path):
    assert map_pattern("uri", "gateway_log_path").match(path)["sv_path"] == path


@pytest.mark.parametrize("path", [
    "/v1/x/eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl", RUN + "?token=abc", RUN + "/a=b", "/v1/run%20s",
    "/v1/projects/a b", "/v1/x/" + "a" * 60, "/v1/x/ghp_16C7e42F292c6912E7710c838347Ae178B4a", "/v1//x",
    "/v1/x/0f9e8d7c6b5a49382716051423324150", "/v1/x/" + "f" * 32, "/v1/user@example.test", "/v1/x\n{}", "/callback",
])
def test_any_other_path_is_redacted(path):
    assert not map_pattern("uri", "gateway_log_path").fullmatch(path)


@pytest.mark.parametrize("value,kept", [
    (f"00-{TRACE}-1234567890abcdef-01", True), ("", False), ("garbage", False),
    ("00-" + "0" * 32 + "-1234567890abcdef-01", False), (f"00-{TRACE}-{'0' * 16}-01", False),
    (f"ff-{TRACE}-1234567890abcdef-01", False), (f"00-{TRACE}-1234567890abcdef-01-secret", False),
    (f"00-{TRACE.upper()}-1234567890abcdef-01", False),
])
def test_client_trace_acceptance_equals_the_control_plane(value, kept):
    from inv.tracing import request_trace

    assert bool(map_pattern("http_traceparent", "client_trace_id").fullmatch(value)) is kept
    trace, _parent = request_trace([(b"traceparent", value.encode())])
    assert (trace == TRACE) is kept


def test_log_format_lists_only_reviewed_variables_and_every_v1_proxy_forwards_the_trace():
    content = NGINX_CONF.read_text("utf-8")
    declared = re.search(r"log_format gateway_access escape=json(.*?);\n", content, re.S)[1]
    assert set(re.findall(r'"(\w+)":"\$', declared)) == FIELDS - {"schema"}
    assert set(re.findall(r"\$(\w+)", declared)) == {
        "msec", "request_time", "request_id", "gateway_trace_id", "gateway_trace_origin", "upstream_trace_id",
        "request_method", "gateway_log_path", "status", "upstream_status", "upstream_response_time",
        "request_completion"}
    blocks = re.findall(r"location [^{]*?/v1/[^{]*\{[^}]*proxy_pass[^}]*\}", content)
    assert len(blocks) == 4
    assert all("proxy_set_header traceparent $gateway_traceparent;" in block for block in blocks)
    assert "access_log /dev/stdout privacy;" in content


def prepare(tmp_path, mode=None):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    env = {"PORTAL_STATE_DIR": to_posix_path(state)} | ({"PORTAL_ACCESS_LOG": mode} if mode else {})
    done = bash(f'source "{to_posix_path(UP)}"; prepare_access_log && printf "%s\\n" "${{ACCESS_LOG_MOUNTS[@]}}"', **env)
    return state, done


def test_launcher_prepares_a_private_host_directory_and_two_mounts(tmp_path):
    state, done = prepare(tmp_path)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.split()
    assert lines[::2] == ["--mount", "--mount"]
    assert lines[1].endswith("target=/etc/nginx/conf.d/gateway-access-log.conf,readonly")
    assert lines[3].endswith("/access-log,target=/var/log/saintvision-gateway")
    assert (state / "gateway-access-log.conf").read_text("utf-8") == (
        "access_log /var/log/saintvision-gateway/gateway-access.jsonl gateway_access if=$gateway_log_request;\n")
    if os.name != "nt":
        assert (state / "access-log").stat().st_mode & 0o777 == 0o700


def test_off_switch_mounts_nothing_and_a_typo_stops_before_docker(tmp_path):
    state, off = prepare(tmp_path, "off")
    assert off.returncode == 0 and "--mount" not in off.stdout and not (state / "access-log").exists()
    _state, typo = prepare(tmp_path, "yes")
    assert typo.returncode != 0 and "must be 'on' or 'off'" in typo.stderr
    text = UP.read_text("utf-8")
    assert text.count('"${ACCESS_LOG_MOUNTS[@]}" \\\n') == 2
    assert text.index("\n    prepare_access_log\n") < text.index("\n    run_staging_preflight\n")


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need a privilege on Windows; hosted Linux covers it")
def test_a_symbolic_link_is_refused(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "state/access-log").symlink_to(tmp_path / "elsewhere")
    _state, done = prepare(tmp_path)
    assert done.returncode != 0 and "symbolic link" in done.stderr


# ----------------------------------------------------------- rotation, fake docker


def rotate(tmp_path, *, kill="exit 0", service="portal", wait="3", content="one\ntwo\n"):
    logs = tmp_path / "state/access-log"
    logs.mkdir(parents=True)
    active = logs / "gateway-access.jsonl"
    active.write_bytes(content.encode())
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "docker").write_bytes(f"""#!/usr/bin/env bash
if [[ "$1" == kill ]]; then {kill}; fi
case "$*" in
  *service*) echo {service};; *workload*) echo intranet-portal;; *node*) echo node2;; *instance*) echo main;;
esac
""".encode())
    (binary / "docker").chmod(0o755)
    done = bash(f'export PATH="{to_posix_path(binary)}:$PATH"; bash "{to_posix_path(ROTATE)}"',
                PORTAL_STATE_DIR=to_posix_path(tmp_path / "state"), PORTAL_ROTATE_WAIT_SECONDS=wait,
                ACTIVE_LOG=to_posix_path(active))
    assert not (logs / ".rotate.lock").exists()
    return done, active, sorted(logs.glob("gateway-access-*.jsonl"))


def test_rotation_seals_the_archive_and_leaves_a_fresh_file(tmp_path):
    done, active, archives = rotate(tmp_path, kill=': > "$ACTIVE_LOG"; exit 0', wait="20")
    assert done.returncode == 0, done.stderr
    (archive,) = archives
    assert archive.read_bytes() == b"one\ntwo\n" and active.read_bytes() == b""
    digest, name = Path(str(archive) + ".sha256").read_text("utf-8").split()
    assert digest == hashlib.sha256(b"one\ntwo\n").hexdigest() and name.lstrip("*") == archive.name


@pytest.mark.parametrize("kill,message", [("exit 1", "could not be signalled"), ("exit 0", "did not reopen")])
def test_failed_rotation_puts_the_log_back(tmp_path, kill, message):
    done, active, archives = rotate(tmp_path, kill=kill, wait="1")
    assert done.returncode == 1 and message in done.stderr
    assert archives == [] and active.read_bytes() == b"one\ntwo\n"


def test_rotation_never_touches_a_foreign_container_or_an_empty_log(tmp_path):
    done, active, archives = rotate(tmp_path / "foreign", service="other")
    assert done.returncode == 1 and "owner tuple" in done.stderr and archives == [] and active.exists()
    done, active, archives = rotate(tmp_path / "empty", content="")
    assert done.returncode == 0 and "Nothing to rotate" in done.stdout and archives == []


# ------------------------------------------------------------ the real container

hosted = pytest.mark.skipif(not (os.getenv("CI") and sys.platform == "linux"),
                            reason="real Nginx container runs on hosted Linux CI only")


def docker(*arguments, check=True):
    return subprocess.run(["docker", *map(str, arguments)], capture_output=True, text=True, timeout=120, check=check)


class Upstream(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list = []

    def do_GET(self):
        from inv.tracing import request_trace

        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size).decode()
        values = self.headers.get_all("traceparent") or []
        self.seen.append({"path": self.path, "traceparent": values, "body": body,
                          "authorization": self.headers.get("Authorization"), "cookie": self.headers.get("Cookie")})
        _trace, parent = request_trace([(b"traceparent", v.encode()) for v in values])
        answer = b'{"ok":true}'
        self.send_response(200)
        self.send_header("traceparent", parent)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    do_POST = do_GET

    def log_message(self, *_arguments):
        pass


def certificates(folder):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic gateway test")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
                   .not_valid_after(now + timedelta(hours=2))
                   .add_extension(x509.SubjectAlternativeName(
                       [x509.DNSName("portal.sv.lan"), x509.DNSName("cp.sv.lan")]), critical=False)
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .sign(key, hashes.SHA256()))
    (folder / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (folder / "cert.pem").chmod(0o644)
    (folder / "key.pem").chmod(0o400)


class Gateway:
    def __init__(self, folder, port, sink):
        self.folder, self.name = folder, "sv-gateway-log-" + uuid4().hex[:12]
        (folder / "upstream.conf").write_text(
            f"upstream control_plane {{ server cp.sv.lan:{port}; keepalive 32; }}\n", "utf-8")
        mount = lambda source, target: ("--mount", f"type=bind,source={source},target={target},readonly")  # noqa: E731
        image = re.search(r"^FROM (nginx:\S+)", (PORTAL / "Dockerfile").read_text("utf-8"), re.M)[1]
        labels = {"service": "portal", "workload": "intranet-portal", "node": "node2", "instance": "main"}
        started = docker(
            "run", "-d", "--name", self.name, "--read-only", "--cap-drop", "ALL", "--memory", "256m",
            "--user", f"{os.getuid()}:{os.getgid()}", "--add-host", "cp.sv.lan:host-gateway",
            *(part for key, value in labels.items() for part in ("--label", f"ai.saintvision.{key}={value}")),
            "--tmpfs", "/tmp", "--tmpfs", "/var/cache/nginx", "--tmpfs", "/var/run", "--publish", "127.0.0.1::443",
            *mount(NGINX_CONF, "/etc/nginx/nginx.conf"),
            *mount(PORTAL / "security-headers.conf", "/etc/nginx/security-headers.conf"),
            *mount(folder / "upstream.conf", "/etc/nginx/conf.d/upstream.conf"),
            *mount(folder / "cert.pem", "/etc/nginx/certs/portal.crt"),
            *mount(folder / "cert.pem", "/etc/nginx/certs/ca-bundle.crt"),
            *mount(folder / "key.pem", "/etc/nginx/certs/portal.key"),
            *sink, image, "nginx", "-g", "daemon off;", check=False)
        assert started.returncode == 0, started.stderr
        self.port = int(docker("port", self.name, "443/tcp").stdout.splitlines()[0].rsplit(":", 1)[1])
        for _ in range(60):
            if self.get("/healthz", check=False)[0] == 200:
                return
            time.sleep(0.25)
        pytest.fail("gateway did not start: " + docker("logs", self.name, check=False).stderr[-2000:])

    def get(self, path, *extra, check=True):
        done = subprocess.run(
            ["curl", "-sS", "--path-as-is", "--max-time", "15", "--cacert", str(self.folder / "cert.pem"),
             "--resolve", f"portal.sv.lan:{self.port}:127.0.0.1", "-w", "\n%{http_code}", "-D", "-", *extra,
             f"https://portal.sv.lan:{self.port}{path}"], capture_output=True, text=True, timeout=30)
        if check:
            assert done.returncode == 0, done.stderr
        code = done.stdout.rsplit("\n", 1)[-1]
        return (int(code) if code.isdigit() else 0), done.stdout

    def close(self):
        docker("rm", "-f", self.name, check=False)


@pytest.fixture
def upstream(tmp_path):
    certificates(tmp_path)
    Upstream.seen = []
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Upstream)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def gateway_log(tmp_path, upstream):
    state, done = prepare(tmp_path)
    assert done.returncode == 0, done.stderr
    gateway = Gateway(tmp_path, upstream.server_address[1], done.stdout.split())
    gateway.log = state / "access-log/gateway-access.jsonl"
    gateway.state = state
    yield gateway
    gateway.close()


def records(path, count):
    for _ in range(40):                                        # the line is written after the response
        lines = path.read_text("utf-8").splitlines()
        if len(lines) >= count:
            break
        time.sleep(0.1)
    return [json.loads(line) for line in lines]


@hosted
def test_real_log_has_precise_time_and_ids_and_no_secret(gateway_log):
    secrets = ["qs-secret", "cookie-secret", "bearer-secret", "body-secret", "referer-secret", "path-secret",
               "encoded-secret", "header-secret"]
    before = time.time()
    status, answer = gateway_log.get(
        RUN + "/cancel?token=qs-secret", "-X", "POST", "-H", "Cookie: s=cookie-secret", "-H",
        "Authorization: Bearer bearer-secret", "-H", "Referer: https://x.test/?referer-secret", "-H",
        "traceparent: header-secret", "-H", "X-Tenant-ID: tenant-claim", "-d", '{"v":"body-secret"}')
    after = time.time()
    assert status == 200
    gateway_log.get("/v1/x/eyJhbGci.path-secret.sig")
    gateway_log.get("/v1/x%3Ftoken=encoded-secret")
    gateway_log.get("/v1/health", "-H", f"traceparent: 00-{TRACE}-1234567890abcdef-01")
    gateway_log.get("/callback?code=qs-secret")
    rows = records(gateway_log.log, 4)
    raw = gateway_log.log.read_text("utf-8")
    assert len(rows) == 4 and all(set(row) == FIELDS for row in rows)
    assert not any(secret in raw for secret in [*secrets, "tenant-claim"])

    first = rows[0]
    arrival = float(first["endedAtEpoch"]) - float(first["requestSeconds"])
    assert re.fullmatch(r"\d+\.\d{3}", first["endedAtEpoch"])
    assert before - 0.05 <= arrival <= float(first["endedAtEpoch"]) <= after + 0.05
    assert first["path"] == RUN + "/cancel" and first["method"] == "POST" and first["status"] == "200"
    assert [row["path"] for row in rows[1:]] == ["redacted", "redacted", "/v1/health"]
    assert len({row["requestId"] for row in rows}) == 4
    assert first["traceOrigin"] == "gateway" and rows[3]["traceOrigin"] == "client"

    # The same trace is in the log, at the Control Plane and in the caller's response.
    sent = Upstream.seen[0]
    assert sent["traceparent"][0].split("-")[1] == first["traceId"] == first["upstreamTraceId"]
    assert first["traceId"] in answer
    assert Upstream.seen[3]["traceparent"] == [f"00-{TRACE}-1234567890abcdef-01"] and rows[3]["traceId"] == TRACE
    # Logging less does not forward less.
    assert sent["path"].endswith("?token=qs-secret") and sent["body"] == '{"v":"body-secret"}'
    assert sent["authorization"] == "Bearer bearer-secret" and sent["cookie"] == "s=cookie-secret"


@hosted
@pytest.mark.parametrize("path", ["/callback", "/approval-callback"])
def test_real_login_callback_keeps_its_code_out_of_both_logs_and_the_next_referer(tmp_path, upstream, path):
    _state, done = prepare(tmp_path)
    page = tmp_path / "index.html"
    page.write_text("synthetic page", "utf-8")
    gateway = Gateway(tmp_path, upstream.server_address[1], [
        *done.stdout.split(), "--mount", f"type=bind,source={page},target=/usr/share/nginx/html/index.html,readonly"])
    try:
        answers = [gateway.get(path + "?code=login-secret")]
        page.chmod(0)
        answers.append(gateway.get(path + "?code=login-secret"))
        assert gateway.get("/index.html")[0] == 403
        assert [status for status, _ in answers] == [200, 403]
        for _, answer in answers:
            headers = [line.split(":", 1) for line in answer.split("\n\n")[0].replace("\r", "").splitlines() if ":" in line]
            values = {name.lower(): value.strip() for name, value in headers}           # a browser also takes the last one
            assert values["referrer-policy"] == "no-referrer" and values["cache-control"] == "no-store"
            assert {"content-security-policy", "strict-transport-security", "x-frame-options",
                    "x-content-type-options", "permissions-policy"} <= set(values)
        logged = docker("logs", gateway.name)
        assert "Permission denied" in logged.stderr             # the same fault elsewhere is written down
        assert "login-secret" not in logged.stdout + logged.stderr
    finally:
        page.chmod(0o600)
        gateway.close()


@hosted
def test_real_rotation_under_load_loses_nothing(gateway_log):
    total, sent = 240, []

    def one(_number):
        assert gateway_log.get("/v1/health")[0] == 200
        sent.append(1)

    environment = {"PORTAL_STATE_DIR": str(gateway_log.state), "PORTAL_CONTAINER_NAME": gateway_log.name}
    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(one, number) for number in range(total)]
        for _ in range(2):
            while gateway_log.log.stat().st_size == 0:
                time.sleep(0.05)
            done = bash(f'bash "{ROTATE}"', **environment)
            assert done.returncode == 0, done.stderr
        for future in futures:
            future.result()
    archives = sorted(gateway_log.log.parent.glob("gateway-access-*.jsonl"))
    assert len(archives) == 2
    for archive in archives:
        assert Path(str(archive) + ".sha256").read_text().split()[0] == hashlib.sha256(archive.read_bytes()).hexdigest()
    deadline = time.time() + 5
    while True:
        rows = [json.loads(line) for path in [*archives, gateway_log.log] for line in path.read_text().splitlines()]
        if len(rows) == total or time.time() > deadline:
            break
        time.sleep(0.1)
    assert len(sent) == len(rows) == len({row["requestId"] for row in rows}) == total


@hosted
def test_real_full_disk_and_missing_sink_leave_requests_unaffected(tmp_path, upstream):
    _state, done = prepare(tmp_path)
    sink = done.stdout.split()[:2]
    full = Gateway(tmp_path, upstream.server_address[1],
                   [*sink, "--mount", "type=tmpfs,target=/var/log/saintvision-gateway,tmpfs-size=4096,tmpfs-mode=1777"])
    try:
        assert [full.get("/v1/health")[0] for _ in range(40)] == [200] * 40
        errors = docker("logs", full.name).stderr              # the operator can see the loss
        assert 'write() to "/var/log/saintvision-gateway/gateway-access.jsonl"' in errors
        assert "was incomplete" in errors or "No space left on device" in errors
    finally:
        full.close()
    bare = Gateway(tmp_path, upstream.server_address[1], [])    # PORTAL_ACCESS_LOG=off
    try:
        assert bare.get("/v1/health")[0] == 200
    finally:
        bare.close()
