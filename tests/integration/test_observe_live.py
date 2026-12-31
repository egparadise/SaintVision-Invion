"""현장 명령을 실제 통합 서버(HTTPS)와 PostgreSQL에 대고 돌린다.

노드 5대의 신호는 제품의 관찰 코드(NodeObservation)와 관찰 잠금(singleton)으로 만든다.
노드 프로그램 자체는 띄우지 않는다. 값은 모두 시험용이다.

로그인 시험은 후보에서 빌드한 실제 포털 화면과 저장소의 모의 로그인 서버(MockIdp)를 쓴다.
모의 서버가 주는 토큰은 실제 API가 서명까지 확인한다. 실제 Keycloak은 쓰지 않는다.
"""
import contextlib
import http.server
import ipaddress
import json
import mimetypes
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL

import observe_five_nodes as tool
from inv.ids import new_id
from inv.node_channels import node_uri, provision_channel
from inv.observation import NodeObservation
from inv.observer_release import singleton
from inv.tooling import NodePrincipal
from jwt_support import jwt_fixture
from pki_support import authority, issue
from saintvision.ids import new_id as business_id
from saintvision.server import create_app
from test_server_container import business_login  # noqa: F401
from tools import render_portal_idp_config as renderer
from tools import verify_portal_idp_csp_browser as mock
from tools import verify_portal_login_acceptance as official

pytestmark = pytest.mark.postgres
CPU, MEMORY = 8000, 16 * 1024 ** 3
ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "apps/web/dist"


class Fleet:
    """1초마다 다섯 노드의 신호를 제품 코드로 기록하고 45초 침묵을 offline으로 바꾼다."""

    def __init__(self, env, nodes):
        self.env, self.nodes, self.silent = env, nodes, set()
        self.observer, self.stop, self.errors = NodeObservation(env.db, None), threading.Event(), []

    def beat(self, node):
        proof, request = self.observer.begin(node)
        response = dict(nonce=request["nonce"], tenantId=self.env.tenant, nodeId=node.node_id,
                        recoveryEpoch=self.env.epoch, profileVersion="a" * 64,
                        observedAt=datetime.now(timezone.utc).isoformat())
        self.observer.accept(node, proof, request, response, snapshot=dict(
            response, sampleMillis=100, cpuCapacityMillis=CPU, cpuBusyMillis=10, memoryCapacityBytes=MEMORY,
            memoryAvailableBytes=MEMORY // 2, osType="linux", agentVersion="0.1.0", gpuDevices=[]))

    def once(self):
        for node in self.nodes:
            if node.node_id not in self.silent:
                self.beat(node)
        self.observer.mark_offline(self.env.tenant)

    def loop(self):
        while not self.stop.wait(1):
            try:
                self.once()
            except Exception as exc:  # noqa: BLE001 - 접속을 끊는 시험에서도 이어 간다.
                self.errors.append(type(exc).__name__)

    @contextlib.contextmanager
    def running(self, lock=True):
        held = singleton(self.env.runtime, self.env.tenant) if lock else contextlib.nullcontext()
        with held:
            self.once()
            thread = threading.Thread(target=self.loop, daemon=True)
            thread.start()
            try:
                yield self
            finally:
                self.stop.set()
                thread.join(timeout=15)
                self.stop.clear()


class Gateway:
    """관문처럼 한 주소에서 빌드한 포털과 실제 API를 함께 준다. API가 받은 요청을 적는다."""

    def __init__(self, app, rendered):
        self.app, self.seen, self.rendered = app, [], rendered
        self.headers = [(k.encode(), v.encode()) for k, v in mock.ADD_HEADER.findall(
            (rendered / "security-headers.conf").read_text("utf-8"))]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(("/v1", "/healthz", "/readyz")):
            if scope["type"] == "http":
                self.seen.append((scope["method"], scope["path"]))
            return await self.app(scope, receive, send)
        if scope["method"] != "GET":
            self.seen.append((scope["method"], scope["path"]))
        path = self.rendered / "auth-config.js" if scope["path"] == "/auth-config.js" else DIST / scope["path"][1:]
        if not path.is_file():
            path = DIST / "index.html"
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        await send({"type": "http.response.start", "status": 200,
                    "headers": [*self.headers, (b"content-type", kind.encode())]})
        await send({"type": "http.response.body", "body": path.read_bytes()})


class Idp(mock.MockIdp):
    """저장소의 모의 로그인 서버. 접근 토큰만 실제 API가 받는 서명과 값으로 준다."""

    def __init__(self, issuer, portal, identity, token):
        super().__init__(issuer, "field", issuer, 300, renderer.CLIENT_ID, portal + "/callback", portal)
        self.key.key, self.key.kid, self.key.jwk = identity.key, "synthetic-1", identity.bundle["keys"][0]
        self.make = token

    def _tokens(self, nonce):
        value = super()._tokens(nonce)
        value["access_token"] = self.make()
        self.issued_secrets.append(value["access_token"])
        return value


def web_certificate(folder):
    """Chromium이 받는 RSA 인증서. 이 파일 자체가 ca.pem이 된다."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "field-portal")]), datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    private(folder / "web.pem", pem)
    private(folder / "web.key", key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem, mock.base64.b64encode(mock.hashlib.sha256(spki).digest()).decode()


@contextlib.contextmanager
def served_idp(idp, origin, folder):
    cert, key, spki = mock.mock_tls_identity(mock.urlsplit(origin).hostname, folder)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _any(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, headers, payload = idp.handle(
                self.command, origin + self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            self.send_response(status)
            for name, value in {**headers, "Content-Length": str(len(payload))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_OPTIONS = _any

    server = mock.serve(Handler, tls)
    try:
        yield server.server_address[1], spki
    finally:
        server.shutdown()


def private(path, data):
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(0o600)


@pytest.fixture
def field(env, tmp_path, monkeypatch, business_login):  # noqa: F811
    issuer = renderer.clean_issuer(renderer.template_defaults()["issuer"])
    identity = jwt_fixture(tmp_path, env.tenant, issuer=issuer)
    subject = identity.subject("requester")
    ca, nodes, certificates = authority(), [NodePrincipal(env.tenant, env.node)], {}
    with psycopg.connect(env.owner) as db:
        db.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'field')",
                   (env.tenant, uuid4().hex))
        db.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,'field')",
                   (env.tenant, business_id("user"), subject))
        db.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id) "
                   "SELECT tenant_id,user_id,external_subject FROM public.users WHERE tenant_id=%s", (env.tenant,))
        db.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)"
                   " VALUES(%s,%s,%s,true,false)", (env.tenant, env.project, subject))
        for _ in range(4):
            nodes.append(NodePrincipal(env.tenant, new_id("nod")))
            db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                       (env.tenant, nodes[-1].node_id, env.epoch))
            db.execute("INSERT INTO inv.resources VALUES(%s,%s,%s,'cpu',%s,%s)",
                       (env.tenant, new_id("res"), nodes[-1].node_id, CPU, CPU // 2))
        for node in nodes:
            db.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
                       (env.tenant, env.project, node.node_id))
    for node in nodes:
        certificates[node.node_id] = issue(ca, node_uri(node, env.epoch), server=True)
        with psycopg.connect(env.owner) as db:
            provision_channel(db, node, epoch=env.epoch, endpoint="https://127.0.0.1:8443",
                              certificate_der=certificates[node.node_id].der, expected_version=0)

    config = tmp_path / "api-config.json"
    private(config, json.dumps({"identity": {
        "tenant_id": env.tenant, "issuer": identity.issuer, "audience": identity.audience,
        "client_ids": [renderer.CLIENT_ID], "jwks_file": str(identity.path)}, "business": True}))
    info, (role, password) = conninfo_to_dict(env.runtime), business_login
    monkeypatch.setenv("INV_API_CONFIG", str(config))
    monkeypatch.setenv("INV_RUNTIME_DSN", env.runtime)
    monkeypatch.setenv("INV_RECOVERY_EPOCH", env.epoch)
    monkeypatch.setenv("INV_BUSINESS_DSN", URL.create(
        "postgresql+psycopg", username=role, password=password, host=info["host"],
        port=int(info["port"]), database=info["dbname"]).render_as_string(hide_password=False))

    pem, web_spki = web_certificate(tmp_path)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    portal = f"https://127.0.0.1:{sock.getsockname()[1]}"

    def token(**claims):
        return identity.token(claims={"client_id": renderer.CLIENT_ID, "scope": "openid inv.api", **claims})

    idp, rendered = Idp(issuer, portal, identity, token), tmp_path / "rendered"
    for name, value in (("discovery", idp.discovery()), ("certs", idp.certs())):
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    assert renderer.main(["render", "--profile", "cutover", "--discovery-file", str(tmp_path / "discovery.json"),
                          "--live-jwks-file", str(tmp_path / "certs.json"), "--redirect-uri", portal + "/callback",
                          "--out-dir", str(rendered)]) == 0
    app = Gateway(create_app(), rendered)
    server = uvicorn.Server(uvicorn.Config(
        app, log_level="error", access_log=False, lifespan="on",
        ssl_certfile=str(tmp_path / "web.pem"), ssl_keyfile=str(tmp_path / "web.key")))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    for _ in range(150):
        if server.started:
            break
        time.sleep(0.1)
    assert server.started

    site, out = tmp_path / "site", tmp_path / "out"
    site.mkdir(mode=0o700)
    out.mkdir(mode=0o700)
    expected = {"nodes": [{
        "label": f"PC{i}", "nodeId": n.node_id, "gpuCount": 0, "cpuMillis": CPU, "memoryBytes": MEMORY,
        "certificateSha256": certificates[n.node_id].fingerprint,
        "certificateNotAfter": certificates[n.node_id].cert.not_valid_after_utc.isoformat(),
    } for i, n in enumerate(nodes, 1)]}
    private(site / "nodes.json", json.dumps(expected))
    private(site / "api.json", json.dumps({
        "baseUrl": portal, "tenantId": env.tenant, "projectId": env.project}))
    private(site / "ca.pem", pem)
    for name in (tool.RECEIPT, "auth-config.js"):
        private(site / name, (rendered / name).read_bytes())
    private(site / "database.dsn", env.runtime)
    f = SimpleNamespace(env=env, nodes=nodes, site=site, out=out, expected=expected, app=app, idp=idp, token=token,
                        fleet=Fleet(env, nodes), password=info["password"], real_login=tool.log_in,
                        args=["--candidate", str(ROOT), "--site", str(site), "--out", str(out)])
    origin = mock.origin_of(issuer)

    def quick_login(site_value, _candidate, _say):
        """로그인 창을 쓰지 않는 시험에서만 쓴다. 토큰은 같은 방식으로 메모리에만 둔다."""
        value = f.token()
        site_value.signed_in(value, official.SecretIndex([value]), {"loggedOut": True})

    monkeypatch.setattr(tool, "log_in", quick_login)
    try:
        with served_idp(idp, origin, tmp_path) as (port, spki):
            f.chromium = (f"--ignore-certificate-errors-spki-list={spki},{web_spki}",
                          f"--host-resolver-rules=MAP {mock.urlsplit(origin).hostname} 127.0.0.1:{port}, "
                          "EXCLUDE 127.0.0.1, MAP * ~NOTFOUND")
            yield f
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()


def result(f):
    path = max(f.out.glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
    return json.loads(path.read_text("utf-8"))


def verdicts(f, *wanted):
    return {(r["target"], r["item"]): r["detail"] for r in result(f)["results"] if r["verdict"] in wanted}


def quick(f, monkeypatch, *, wait=1.5):
    """기다리는 시간만 줄여 같은 명령을 부른다."""
    monkeypatch.setattr(tool, "ROUND_WAIT", wait)
    return tool.main(["check", *f.args])


def split_sites(f, tmp_path):
    """두 PC처럼 폴더를 나눈다. 각 폴더에는 그 명령에 필요한 파일만 둔다."""
    names = {"db": ("database.dsn",), "api": ("ca.pem", tool.RECEIPT, "auth-config.js"), "compare": ()}
    found = {}
    for kind, extra in names.items():
        site, out = tmp_path / f"{kind}-site", tmp_path / f"{kind}-out"
        site.mkdir(mode=0o700)
        out.mkdir(mode=0o700)
        for name in ("nodes.json", "api.json", *extra):
            private(site / name, (f.site / name).read_bytes())
        found[kind] = SimpleNamespace(out=out, args=["--site", str(site), "--out", str(out)])
    return found


def start_db(sites, seconds):
    return subprocess.Popen([sys.executable, "-I", tool.__file__, "db", "--run", "one", *sites["db"].args,
                             "--seconds", str(seconds)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def compare_args(sites):
    args = ["compare", *sites["compare"].args]
    for kind in ("db", "api"):
        (path,) = sites[kind].out.glob("part-*.jsonl")
        args += [f"--{kind}", str(path), f"--{kind}-sha256", mock.hashlib.sha256(path.read_bytes()).hexdigest()]
    return args


def table_contents(owner):
    """모든 표의 내용과 지금까지의 쓰기 횟수."""
    with psycopg.connect(owner) as db:
        tables = db.execute("SELECT schemaname,tablename FROM pg_tables WHERE schemaname IN ('inv','public')"
                            " ORDER BY 1,2").fetchall()
        found = {}
        for schema, table in tables:
            found[schema + "." + table] = db.execute(sql.SQL(
                "SELECT count(*), md5(coalesce(string_agg(t::text, E'\\n' ORDER BY t::text), '')) FROM {}.{} t"
            ).format(sql.Identifier(schema), sql.Identifier(table))).fetchone()
    time.sleep(1.5)      # 다른 연결의 집계가 올라올 시간
    with psycopg.connect(owner) as db:
        counts = db.execute("SELECT schemaname||'.'||relname, n_tup_ins, n_tup_upd, n_tup_del"
                            " FROM pg_stat_user_tables ORDER BY 1").fetchall()
        sequences = db.execute("SELECT schemaname||'.'||sequencename, last_value FROM pg_sequences ORDER BY 1").fetchall()
    return found, counts, sequences


#: 시험용 이름 연결과 인증서 고정만 넣는다. 나머지는 현장에서 부르는 것과 같다.
LAUNCH = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("observe_five_nodes", sys.argv[1])
tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
tool.CHROMIUM_ARGS = json.loads(sys.argv[2])
raise SystemExit(tool.main(sys.argv[3:]))
"""


def test_healthy_five_nodes_with_the_real_command_and_login(field):
    f = field
    with f.fleet.running():
        time.sleep(2)
        f.app.seen.clear()
        done = subprocess.run([sys.executable, "-I", "-c", LAUNCH, tool.__file__, json.dumps(f.chromium), "check", *f.args],
                              capture_output=True, text=True, timeout=180)
    assert done.returncode == tool.EXIT_OK, done.stdout + done.stderr
    assert done.stderr == ""
    assert "[다름]" not in done.stdout and "볼 수 없는 항목은 따로 확인" in done.stdout
    assert "[확인 못 함] 다른 PC에서 도는 옛 관찰 프로그램" in done.stdout
    assert f.app.seen and {method for method, _ in f.app.seen} == {"GET"}
    assert {re.sub(r"(nod|prj)_\w+", "X", path) for _, path in f.app.seen} >= {
        "/v1/session", "/v1/nodes", "/v1/nodes/X", "/v1/projects/X/node-certificates", "/v1/projects/X/nodes/X/resource-usage"}
    value = result(f)
    assert value["exitCode"] == 0 and value["counts"]["확인 못 함"] == 0
    assert {r["target"] for r in value["results"]} == {"공통", "PC1", "PC2", "PC3", "PC4", "PC5"}
    assert len(value["rounds"]) == 3
    texts = [done.stdout] + [p.read_text("utf-8") for p in f.out.iterdir()]
    issued = official.SecretIndex(f.idp.issued_secrets)
    assert issued.count >= 4 and not any(issued.found_in(text) for text in texts)
    assert value["login"]["loggedOut"] is True
    grants = [e["grant"] for e in f.idp.log if e["method"] == "POST"]
    assert grants == ["authorization_code"]
    assert [e["accepted"] for e in f.idp.log if e["path"].endswith("/logout")] == [True]
    for secret in (f.env.runtime, f.password, "https://127.0.0.1", ":8443"):
        assert all(secret not in text for text in texts)
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in f.out.iterdir())


def test_healthy_five_nodes_read_from_two_places(field, tmp_path):
    """DB만 읽는 명령, 실제 로그인으로 API만 읽는 명령, 두 파일을 대조하는 명령을 따로 띄운다."""
    f, sites = field, split_sites(field, tmp_path)
    with f.fleet.running():
        time.sleep(2)
        f.app.seen.clear()
        database = start_db(sites, 90)
        api = subprocess.run(
            [sys.executable, "-I", "-c", LAUNCH, tool.__file__, json.dumps(f.chromium), "api", "--run", "one",
             "--candidate", str(ROOT), *sites["api"].args], capture_output=True, text=True, timeout=180)
        shown = database.communicate(timeout=120)[0]
    assert api.returncode == 0 and api.stderr == "", api.stdout + api.stderr
    assert database.returncode == 0, shown
    assert "아직 대조하지 않았습니다" in shown and "아직 대조하지 않았습니다" in api.stdout
    assert {method for method, _ in f.app.seen} == {"GET"}
    done = subprocess.run([sys.executable, "-I", tool.__file__, *compare_args(sites)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == tool.EXIT_OK and done.stderr == "", done.stdout + done.stderr
    value = json.loads(next(sites["compare"].out.glob("compare-*.json")).read_text("utf-8"))
    assert value["counts"]["확인 못 함"] == value["counts"]["다름"] == 0 and len(value["rounds"]) == 3
    assert value["login"]["loggedOut"] is True and value["clocks"]["api"]["worst"] < 1
    items = {r["item"] for r in value["results"]}
    assert {"두 PC의 시계", "상태 대조", "신호 시각 대조", "인증서 만료 API 대조", "등록 자원 API 대조"} <= items
    texts = [shown, api.stdout, done.stdout] + [p.read_text("utf-8") for s in sites.values() for p in s.out.iterdir()]
    issued = official.SecretIndex(f.idp.issued_secrets)
    assert not any(issued.found_in(text) for text in texts)
    for secret in (f.env.runtime, f.password, "https://127.0.0.1", ":8443"):
        assert all(secret not in text for text in texts)


@pytest.mark.parametrize("case", ["clock", "project"])
def test_two_places_without_a_common_clock_stay_unknown(field, monkeypatch, tmp_path, case):
    """API를 읽는 PC의 시계가 1초 넘게 다르거나 projectId가 없으면 시각 비교는 확인 못 함이다."""
    f = field
    if case == "project":
        api = json.loads((f.site / "api.json").read_text())
        private(f.site / "api.json", json.dumps({k: v for k, v in api.items() if k != "projectId"}))
    sites, real = split_sites(f, tmp_path), tool.now_utc
    monkeypatch.setattr(tool, "ROUND_WAIT", 1.5)
    with f.fleet.running():
        time.sleep(2)
        database = start_db(sites, 25)
        time.sleep(4)
        with monkeypatch.context() as changed:
            if case == "clock":       # 이 명령이 보는 PC의 벽시계만 1.5초 늦춘다. DB와 서버의 시계는 그대로다.
                changed.setattr(tool, "now_utc", lambda: real() - timedelta(seconds=1.5))
            code = tool.main(["api", "--candidate", str(ROOT), "--run", "one", *sites["api"].args])
        shown = database.communicate(timeout=60)[0]
    assert code == 0 and database.returncode == 0, shown
    code = tool.main(compare_args(sites))
    value = json.loads(next(sites["compare"].out.glob("compare-*.json")).read_text("utf-8"))
    found = {}
    for row in value["results"]:
        found.setdefault(row["item"], set()).add(row["verdict"])
    assert code == tool.EXIT_UNKNOWN, value["results"]
    for item in ("두 PC의 시계", "상태 대조", "신호 시각 대조"):
        assert found[item] == {tool.UNKNOWN}, value["results"]
    assert found["DB 상태"] == found["API 상태"] == {tool.OK}
    if case == "clock":
        assert value["clocks"]["api"]["skew"] == pytest.approx(-1.5, abs=0.3)
        assert found["인증서 만료 API 대조"] == {tool.OK}
    else:
        assert value["clocks"]["api"] is None and found["인증서 만료 API 대조"] == {tool.UNKNOWN}


def test_neither_database_nor_api_is_changed(field, monkeypatch, tmp_path):
    f = field
    f.fleet.once()
    before = table_contents(f.env.owner)
    f.app.seen.clear()
    code = quick(f, monkeypatch, wait=0.5)
    assert code == tool.EXIT_BAD                      # 신호가 늘지 않고 잠금도 없으므로 정상이 아니다.
    assert tool.main(["sample", *f.args, "--seconds", "10"]) in (0, 1, 3)
    sites = split_sites(f, tmp_path)                  # 나눠 실행하는 세 명령도 같다.
    database = start_db(sites, 12)
    assert tool.main(["api", "--candidate", str(ROOT), "--run", "one", *sites["api"].args, "--seconds", "10"]) == 0
    assert database.wait(60) == 0, database.stdout.read()
    assert tool.main(compare_args(sites)) in (0, 1, 3)
    after = table_contents(f.env.owner)
    assert after == before
    assert len(f.app.seen) > 20 and {method for method, _ in f.app.seen} == {"GET"}


def test_the_connection_itself_refuses_writes(field):
    f, reader = field, tool.Reader(tool.Site(field.site))
    for statement in ("UPDATE inv.nodes SET status='offline'",
                      "INSERT INTO inv.node_probes(tenant_id,node_id,nonce) VALUES('%s','%s','%s')" % (
                          f.env.tenant, f.env.node, "a" * 64)):
        with pytest.raises(tool.ReadFailed, match="25006"):
            reader.transaction(lambda c, s=statement: c.execute(s))
    with psycopg.connect(f.env.runtime) as db:        # 같은 계정의 보통 연결은 쓸 수 있어, 막은 것은 이 명령이다.
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (f.env.tenant,))
        assert db.execute("UPDATE inv.nodes SET status=status WHERE node_id=%s", (f.env.node,)).rowcount == 1
        db.rollback()


def test_observer_lock_is_seen_but_not_taken(field, monkeypatch):
    f = field
    with f.fleet.running(lock=False):
        assert quick(f, monkeypatch) == tool.EXIT_BAD
        assert set(verdicts(f, tool.BAD)) == {("공통", "관찰 서비스 잠금")}
        with singleton(f.env.runtime, f.env.tenant):  # 명령이 끝난 뒤에도 관찰 서비스가 잠금을 얻는다.
            assert quick(f, monkeypatch) == tool.EXIT_OK, verdicts(f, tool.BAD, tool.UNKNOWN)
        with singleton(f.env.runtime, f.env.other):   # 다른 조직의 관찰은 세지 않는다.
            assert quick(f, monkeypatch) == tool.EXIT_BAD


def test_each_difference_is_reported(field, monkeypatch):
    f, listed = field, field.expected["nodes"]
    with f.fleet.running():
        def rewrite(change):
            value = json.loads(json.dumps(f.expected))
            change(value["nodes"])
            private(f.site / "nodes.json", json.dumps(value))
            code = quick(f, monkeypatch)
            private(f.site / "nodes.json", json.dumps(f.expected))
            return code, verdicts(f, tool.BAD), verdicts(f, tool.UNKNOWN)

        code, bad, _ = rewrite(lambda n: n[1].update(certificateSha256="0" * 64))
        assert code == tool.EXIT_BAD and set(bad) == {("PC2", "인증서 지문")}
        code, bad, _ = rewrite(lambda n: n[2].update(cpuMillis=CPU + 1))
        assert code == tool.EXIT_BAD and set(bad) == {("PC3", "CPU 목록 대조")}
        code, bad, unknown = rewrite(lambda n: (n[0].pop("certificateSha256"), n[0].pop("gpuCount")))
        assert code == tool.EXIT_UNKNOWN and not bad
        assert set(unknown) == {("PC1", "인증서 지문"), ("PC1", "GPU")}
        # 목록의 한 대를 다른 번호로 바꾸면 빠진 노드와 더 있는 노드가 함께 나온다.
        code, bad, _ = rewrite(lambda n: n[4].update(nodeId="nod_missing"))
        assert code == tool.EXIT_BAD
        assert {("PC5", "DB 값"), ("PC5", "API 값"), ("공통", "DB 노드 목록"), ("공통", "API 노드 목록")} <= set(bad)
        assert listed[4]["nodeId"] in bad[("공통", "DB 노드 목록")]

        with psycopg.connect(f.env.owner) as db:
            db.execute("UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s", (listed[3]["nodeId"],))
        assert quick(f, monkeypatch) == tool.EXIT_BAD
        bad = verdicts(f, tool.BAD)
        assert {("PC4", "DB 상태"), ("PC4", "API 상태")} <= set(bad) and {k[0] for k in bad} == {"PC4"}
        assert ("PC4", "상태 대조") in verdicts(f, tool.OK)     # 둘이 같게 비정상인 것과 서로 다른 것을 구분한다.


def test_a_wrong_api_answer_is_caught(field, monkeypatch):
    """API가 DB와 다른 값을 주면 다름이다. 서버 응답만 중간에서 바꾼다."""
    f, real = field, tool.Api.get
    target = f.expected["nodes"][0]["nodeId"]

    def altered(self, path):
        value = real(self, path)
        for item in value.get("items", []):
            if item["nodeId"] == target and "lastHeartbeatAt" in item:
                item["lastHeartbeatAt"] = "2026-01-01T00:00:00Z"
                item["labels"]["kernelStatus"] = "offline"
            elif item["nodeId"] == target:
                item["certificateNotAfter"] = "2030-01-01T00:00:00+00:00"
        for row in value.get("capabilities", []) if path.endswith(target) else ():
            row["totalQuantity"] += 1
        for row in value.get("resources", []) if target in path else ():
            row["capacity"] += 1
        return value

    monkeypatch.setattr(tool.Api, "get", altered)
    with f.fleet.running():
        assert quick(f, monkeypatch) == tool.EXIT_BAD
    assert {("PC1", i) for i in ("상태 대조", "신호 시각 대조", "인증서 만료 API 대조", "CPU", "메모리",
                                 "등록 자원 API 대조")} <= set(verdicts(f, tool.BAD))
    assert {k[0] for k in verdicts(f, tool.BAD)} == {"PC1"}


def test_the_portal_login_changes_nothing_in_the_product(field, monkeypatch, capsys):
    """로그인 창이 열려 있는 동안에도 제품의 DB는 그대로이고 API는 GET만 받는다."""
    f = field
    monkeypatch.setattr(tool, "CHROMIUM_ARGS", f.chromium)
    f.fleet.once()
    before = table_contents(f.env.owner)
    site = tool.Site(f.site)
    f.real_login(site, ROOT, lambda text: None)
    assert table_contents(f.env.owner) == before
    assert f.app.seen and {method for method, _ in f.app.seen} == {"GET"}
    assert site.token() in f.idp.issued_secrets and site.login["loggedOut"] is True
    assert 200 < site.token_seconds_left() <= 300
    site.forget()
    with pytest.raises(tool.ReadFailed):
        site.token()

    # 로그아웃이 확인되지 않으면 그대로 알린다. 창은 닫힌다.
    f.idp.logout_mode = "confirm"
    monkeypatch.setattr(tool, "LOGOUT_WAIT", 3)
    site = tool.Site(f.site)
    f.real_login(site, ROOT, lambda text: None)
    assert site.login["loggedOut"] is False
    good = [{"target": "공통", "item": "x", "verdict": tool.OK, "detail": ""}]
    assert tool.finish(tool.Output(f.out, site), print, "check", good, {}) == tool.EXIT_UNKNOWN
    assert "[확인 못 함] 공통 · 로그아웃" in capsys.readouterr().out

    # 승인된 설정에 없는 키로 서명한 토큰이면 쓰지 않는다.
    f.idp.logout_mode = "redirect"
    receipt = json.loads((f.site / tool.RECEIPT).read_text())
    private(f.site / tool.RECEIPT, json.dumps({**receipt, "jwksKids": ["other"]}))
    with pytest.raises(tool.Refused, match="승인된 설정과 다름"):
        f.real_login(tool.Site(f.site), ROOT, lambda text: None)


def test_login_is_refused_without_a_screen_or_with_debug_logging(field, monkeypatch):
    site = tool.Site(field.site)
    with monkeypatch.context() as changed:
        changed.delenv("DISPLAY", raising=False)
        changed.delenv("WAYLAND_DISPLAY", raising=False)
        with pytest.raises(tool.Refused, match="화면이 없음"):
            field.real_login(site, ROOT, print)
    monkeypatch.setenv("SSLKEYLOGFILE", "/dev/null")
    with pytest.raises(tool.Refused, match="키 기록"):
        field.real_login(site, ROOT, print)


def test_what_cannot_be_read_is_not_a_pass(field, monkeypatch, capsys):
    f, good = field, field.token
    with f.fleet.running():
        f.token = lambda: good().rsplit(".", 1)[0] + "." + "A" * 342      # 서명이 틀린 토큰
        assert quick(f, monkeypatch) == tool.EXIT_UNKNOWN
        assert "API 응답 401" in capsys.readouterr().out
        assert ("PC1", "API 값") in verdicts(f, tool.UNKNOWN)
        f.app.seen.clear()
        f.token = lambda: good(exp=int(time.time()) + 30)                 # 끝까지 쓸 수 없는 토큰
        assert quick(f, monkeypatch) == tool.EXIT_REFUSED
        assert f.app.seen == []
        f.token = good
        api = json.loads((f.site / "api.json").read_text())
        private(f.site / "api.json", json.dumps({**api, "tenantId": str(uuid4())}))
        capsys.readouterr()
        assert quick(f, monkeypatch) != tool.EXIT_OK
        assert "조직을 확인할 수 없음" in capsys.readouterr().out
        private(f.site / "api.json", json.dumps({k: v for k, v in api.items() if k != "projectId"}))
        assert quick(f, monkeypatch) == tool.EXIT_UNKNOWN
        private(f.site / "api.json", json.dumps(api))
        private(f.site / "ca.pem", authority().pem)       # 승인하지 않은 인증 기관이면 토큰을 보내지 않는다.
        f.app.seen.clear()
        assert quick(f, monkeypatch) == tool.EXIT_UNKNOWN
        assert f.app.seen == []


def test_disconnect_and_return_are_measured_with_the_real_limit(field, tmp_path):
    """PC1의 신호를 끊고 제품의 45초 판정으로 offline이 된 뒤 다시 잇는다. 나눠 실행한 값도 같은지 본다."""
    f, target = field, field.nodes[0].node_id
    with f.fleet.running():
        time.sleep(1)
        timers = [threading.Timer(8, f.fleet.silent.add, (target,)),
                  threading.Timer(65, f.fleet.silent.discard, (target,))]
        for timer in timers:
            timer.start()
        sites, codes = split_sites(f, tmp_path), []
        database = start_db(sites, 82)
        api = threading.Thread(target=lambda: codes.append(tool.main(
            ["api", "--candidate", str(ROOT), "--run", "one", *sites["api"].args, "--seconds", "75"])))
        api.start()
        code = tool.main(["sample", *f.args, "--seconds", "75"])
        api.join()
        shown = database.communicate(timeout=60)[0]
    assert codes == [0] and database.returncode == 0, shown
    split_code = tool.main(compare_args(sites))
    split = json.loads(next(sites["compare"].out.glob("compare-*.json")).read_text("utf-8"))
    assert split_code == tool.EXIT_OK, split["results"]
    value = result(f)
    assert split["episodes"][0]["lastHeartbeatAt"] == value["episodes"][0]["lastHeartbeatAt"]
    assert abs(split["episodes"][0]["seconds"] - value["episodes"][0]["seconds"]) <= 1.5
    assert code == tool.EXIT_OK, value["results"]
    (episode,) = value["episodes"]
    assert episode["node"] == "PC1" and 45 <= episode["seconds"] <= 50
    assert episode["dbBackAt"] and episode["apiBackAt"]
    assert value["unmeasured"] == {"DB": [], "API": []}
    rows = [json.loads(line) for line in (f.out / value["samples"]["file"]).read_text("utf-8").splitlines()]
    for source in ("DB", "API"):
        ends = [r["endedSeconds"] for r in rows if r["source"] == source]
        assert 140 <= len(ends) <= 152                  # 75초 동안 0.5초마다 한 번을 넘지 않는다.
        assert max(b - a for a, b in zip(ends, ends[1:])) <= 1.0


def test_database_outage_is_recorded_as_unmeasured(field):
    f, role = field, sql.Identifier(field.env.runtime_role)

    def cut():
        with psycopg.connect(f.env.owner, autocommit=True) as db:
            db.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(role))
            db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename=%s", (f.env.runtime_role,))

    def back():
        with psycopg.connect(f.env.owner, autocommit=True) as db:
            db.execute(sql.SQL("ALTER ROLE {} LOGIN").format(role))

    f.fleet.once()
    timers = [threading.Timer(4, cut), threading.Timer(8, back)]
    for timer in timers:
        timer.start()
    try:
        code = tool.main(["sample", *f.args, "--seconds", "14"])
    finally:
        for timer in timers:
            timer.join()
        back()
    value = result(f)
    assert code == tool.EXIT_UNKNOWN, value["results"]
    (hole,) = value["unmeasured"]["DB"]
    assert 3 <= hole["seconds"] <= 6.5 and hole["errors"]
    assert hole["to"] < 13                              # 다시 이어진 뒤에는 계속 읽는다.


def test_same_output_folder_cannot_be_used_twice(field, capsys):
    site = tool.Site(field.site)
    held = tool.Output(field.out, site)
    assert tool.main(["check", *field.args]) == tool.EXIT_REFUSED
    assert "이미 실행 중" in capsys.readouterr().out
    held.close()
