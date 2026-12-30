"""Real built production bundle (apps/web/dist) + real 0082 unified server + disposable PG16 + Chromium."""
import base64
from contextlib import contextmanager
import datetime as dt
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from threading import Thread
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import httpx
import psycopg
import pytest
from test_approvals import approval
from test_control_api import api
from test_server_container import business_login
from test_studio_browser import studio_business
from test_approval_browser import pytestmark, ROOT
from inv.ids import new_id as kernel_id
from saintvision.ids import new_id as business_id
from measurement_support import insert_measurement_psycopg

DIST_DIR = ROOT / 'apps' / 'web' / 'dist'


@contextmanager
def synthetic_idp_for(identity, origin, *, actor='alice'):
    codes = {}
    observations = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            params = parse_qs(urlsplit(self.path).query)
            assert urlsplit(self.path).path == '/authorize'
            assert params['response_type'] == ['code'] and params['client_id'] == ['synthetic-web']
            assert params['redirect_uri'] == [origin + '/callback']
            assert params['code_challenge_method'] == ['S256']
            assert params['scope'] == ['inv.api']
            code = secrets.token_urlsafe(32)
            codes[code] = params
            self.send_response(302)
            self.send_header('Location', origin + '/callback?' + urlencode({'code': code, 'state': params['state'][0]}))
            self.end_headers()

        def do_POST(self):
            assert self.path == '/token'
            assert self.headers.get('Origin') == origin
            assert self.headers.get('Content-Type') == 'application/x-www-form-urlencoded'
            assert not self.headers.get('Authorization') and not self.headers.get('traceparent')
            params = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
            original = codes.pop(params['code'][0])
            assert params['grant_type'] == ['authorization_code']
            assert params['redirect_uri'] == original['redirect_uri'] and params['client_id'] == original['client_id']
            digest = base64.urlsafe_b64encode(hashlib.sha256(params['code_verifier'][0].encode()).digest()).decode().rstrip('=')
            assert original['code_challenge'] == [digest]
            observations.append(f'valid PKCE exchange:{actor}')
            value = {'access_token': identity.token(actor), 'token_type': 'Bearer'}
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        yield {
            'idpAuthorizeUrl': base + '/authorize',
            'idpTokenUrl': base + '/token',
            'clientId': 'synthetic-web',
            'scope': 'inv.api',
        }, observations
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def running_business_server(env, tmp_path, identity, *, allowed_origins=(), with_workspace_storage=False):
    cfg_dir = tmp_path / ('srv-' + secrets.token_hex(4))
    cfg_dir.mkdir(mode=0o700)
    cfg_dir.chmod(0o700)
    settings = {
        'identity': {
            'tenant_id': env.tenant,
            'issuer': identity.issuer,
            'audience': identity.audience,
            'client_ids': ['synthetic-web'],
            'jwks_file': str(identity.path),
        },
        'allowedOrigins': list(allowed_origins),
        'business': True,
    }
    if with_workspace_storage:
        working_root = cfg_dir / 'working'
        working_root.mkdir(mode=0o700)
        working_root.chmod(0o700)
        key = Ed25519PrivateKey.generate()
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'synthetic-browser-test')])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, None)
        )
        tls_cert = cfg_dir / 'tls.pem'
        tls_key = cfg_dir / 'tls-key.pem'
        signer = cfg_dir / 'signer.pem'
        tls_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        priv = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        tls_key.write_bytes(priv)
        signer.write_bytes(priv)
        for path in (tls_cert, tls_key, signer):
            path.chmod(0o600)
        settings['workspace'] = {
            'workingRoot': str(working_root),
            'nodeId': env.node,
            'resources': {'cpu': env.resource, 'memory': kernel_id('res')},
            'profile': {
                'version': 'synthetic-browser-test',
                'images': ['sha256:' + 'a' * 64],
                'executables': ['/usr/local/bin/python'],
            },
            'policyVersion': 'synthetic-browser-test',
            'signingKeyFile': str(signer),
            'tls': {
                'ca_file': str(tls_cert),
                'certificate_file': str(tls_cert),
                'key_file': str(tls_key),
            },
        }
    config = cfg_dir / 'api.json'
    config.write_text(json.dumps(settings), encoding='utf-8')
    config.chmod(0o600)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    child_env = {
        **os.environ,
        'INV_API_CONFIG': str(config),
        'INV_RUNTIME_DSN': env.runtime,
        'INV_RECOVERY_EPOCH': env.epoch,
        'PYTHONPATH': os.pathsep.join(str(ROOT / p) for p in ('src', 'services/control-plane/src')),
    }
    process = subprocess.Popen(
        [
            sys.executable, '-m', 'uvicorn', 'saintvision.server:create_app', '--factory',
            '--host', '127.0.0.1', '--port', str(port), '--no-access-log', '--no-proxy-headers',
        ],
        cwd=ROOT,
        env=child_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=3) as client:
            for _ in range(100):
                assert process.poll() is None, 'Configured business server exited before liveness'
                try:
                    if client.get('/healthz').status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                pytest.fail('Configured business server did not become live')
            yield client
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


@contextmanager
def prod_bundle_page(
    api_url,
    port,
    *,
    entry='/agent',
    config=None,
    drop_first_post_projects=False,
    drop_first_post_deployments=False,
    clock_skew_ms=0,
):
    """Serve the actual Vite production build (import.meta.env.PROD === true) with /v1 proxy."""
    assert (DIST_DIR / 'index.html').is_file(), f'Production build missing at {DIST_DIR}'
    api_base = str(api_url).rstrip('/')
    state = {
        'dropped_post_projects': 0,
        'post_project_keys': [],
        'dropped_post_deployments': 0,
        'post_deployment_keys': [],
    }
    import playwright.sync_api as playwright

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _proxy_api(self, method):
            length = int(self.headers.get('Content-Length') or '0')
            body = self.rfile.read(length) if length > 0 else None
            forward_headers = {}
            for key in ('Authorization', 'Content-Type', 'Accept', 'Idempotency-Key', 'X-Inv-Tenant', 'traceparent', 'Origin'):
                val = self.headers.get(key)
                if val is not None:
                    forward_headers[key] = val
            parsed = urlsplit(self.path)
            if method == 'POST' and parsed.path == '/v1/projects':
                state['post_project_keys'].append(forward_headers.get('Idempotency-Key'))
            if method == 'POST' and parsed.path.endswith('/deployments'):
                state['post_deployment_keys'].append(forward_headers.get('Idempotency-Key'))
            with httpx.Client(trust_env=False, timeout=15) as client:
                resp = client.request(method, api_base + self.path, headers=forward_headers, content=body)
            # Simulate a lost HTTP response AFTER PostgreSQL committed the first POST /v1/projects.
            if (
                drop_first_post_projects
                and method == 'POST'
                and parsed.path == '/v1/projects'
                and resp.status_code == 201
                and state['dropped_post_projects'] == 0
            ):
                state['dropped_post_projects'] += 1
                lost = b'Simulated response loss after server commit'
                self.send_response(502)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', str(len(lost)))
                self.end_headers()
                self.wfile.write(lost)
                return
            # Simulate a lost HTTP response AFTER PostgreSQL committed the first POST .../deployments.
            if (
                drop_first_post_deployments
                and method == 'POST'
                and parsed.path.endswith('/deployments')
                and resp.status_code == 201
                and state['dropped_post_deployments'] == 0
            ):
                state['dropped_post_deployments'] += 1
                lost = b'Simulated deployment response loss after server commit'
                self.send_response(502)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Content-Length', str(len(lost)))
                self.end_headers()
                self.wfile.write(lost)
                return
            self.send_response(resp.status_code)
            for k, v in resp.headers.items():
                if k.lower() in ('content-type', 'cache-control', 'x-content-type-options', 'www-authenticate', 'traceparent', 'location'):
                    self.send_header(k, v)
            self.send_header('Content-Length', str(len(resp.content)))
            self.end_headers()
            self.wfile.write(resp.content)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path.startswith('/v1/') or parsed.path in ('/healthz', '/readyz'):
                self._proxy_api('GET')
                return
            rel = parsed.path.lstrip('/')
            candidate = (DIST_DIR / rel).resolve()
            if rel and candidate.is_file() and DIST_DIR.resolve() in candidate.parents:
                target = candidate
            else:
                target = DIST_DIR / 'index.html'
            raw = target.read_bytes()
            ctype, _ = mimetypes.guess_type(str(target))
            self.send_response(200)
            self.send_header('Content-Type', ctype or 'application/octet-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            self._proxy_api('POST')

        def do_PUT(self):
            self._proxy_api('PUT')

        def do_DELETE(self):
            self._proxy_api('DELETE')

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{port}{entry}'
    try:
        with playwright.sync_playwright() as p:
            options = {'headless': True}
            if os.name == 'nt':
                options['channel'] = 'msedge'
            browser = p.chromium.launch(**options)
            try:
                context = browser.new_context(viewport={'width': 1600, 'height': 1000})
                if config:
                    context.add_init_script('window.__SAINTVISION_CONFIG__ = ' + json.dumps(config))
                if clock_skew_ms:
                    context.add_init_script(
                        f"""(() => {{
                            const skew = {int(clock_skew_ms)};
                            const RealDate = Date;
                            class SkewedDate extends RealDate {{
                                constructor(...args) {{
                                    if (args.length === 0) super(RealDate.now() + skew);
                                    else super(...args);
                                }}
                                static now() {{ return RealDate.now() + skew; }}
                            }}
                            window.Date = SkewedDate;
                        }})();"""
                    )
                page = context.new_page()
                page.goto(url)
                yield page, state
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_prod_bundle_hides_simulation_tabs_and_routes(studio_business, tmp_path):
    from playwright.sync_api import expect

    a = studio_business
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    browser_errors = []

    with synthetic_idp_for(a.jwt, origin, actor='alice') as (config, observations), \
         running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], with_workspace_storage=False) as server, \
         prod_bundle_page(server.base_url, port, entry='/agent', config=config) as (page, _proxy):
        page.on('pageerror', lambda error: browser_errors.append(str(error)))
        expect(page.get_by_role('heading', name='SaintVision 로그인')).to_be_visible()
        with page.expect_response(lambda r: r.url.endswith('/v1/session')) as session, \
             page.expect_response(lambda r: r.url.endswith('/v1/projects')) as projects:
            page.get_by_role('button', name='조직 계정으로 로그인').click()

        assert observations == ['valid PKCE exchange:alice']
        assert session.value.status == 200
        assert projects.value.status == 200

        # Production bundle MUST hide recovery/agent/release/editor tabs and block direct simulation entry.
        expect(page.get_by_test_id('header-tab-agent')).to_have_count(0)
        expect(page.get_by_test_id('header-tab-recovery')).to_have_count(0)
        expect(page.get_by_test_id('header-tab-release')).to_have_count(0)
        expect(page.get_by_test_id('header-tab-editor')).to_have_count(0)
        expect(page.get_by_text('자연어 에이전트 실행 및 골든 평가 제어기')).to_have_count(0)

        for target_path, target_code in (('/agent', 'agent'), ('/recovery', 'recovery'), ('/release', 'release')):
            page.evaluate(
                "(p) => { window.history.pushState({}, '', p); window.dispatchEvent(new PopStateEvent('popstate')); }",
                target_path,
            )
            expect(page.get_by_test_id('simulation-route-blocked-notice')).to_be_visible()
            expect(page.get_by_test_id('simulation-route-blocked-notice')).to_contain_text(target_code)

        page.evaluate("window.location.hash = '#editor'")
        expect(page.get_by_test_id('header-tab-editor')).to_have_count(0)
        expect(page.get_by_text('Simulate 412 Conflict')).to_have_count(0)
        expect(page.get_by_test_id('simulation-route-blocked-notice')).to_be_visible()
        expect(page.get_by_test_id('simulation-route-blocked-notice')).to_contain_text('editor')

        page.get_by_test_id('header-tab-nodes').click()
        expect(page.get_by_test_id('node-state-simulation-controls')).to_have_count(0)

        page.get_by_test_id('header-tab-deployment').click()
        expect(page.get_by_test_id('deployment-server-manifest-section')).to_be_visible()
        expect(page.get_by_test_id('deployment-simulation-manifest-section')).to_have_count(0)
        expect(page.get_by_text('202개 검증 항목')).to_have_count(0)

    assert not browser_errors


def test_idempotent_project_create_after_lost_response(studio_business, tmp_path):
    from playwright.sync_api import expect

    a = studio_business
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    browser_errors = []
    project_code = 'e2e-proj-' + secrets.token_hex(4)
    project_name = 'Real E2E Project'

    with synthetic_idp_for(a.jwt, origin, actor='alice') as (config, _obs), \
         running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], with_workspace_storage=False) as server, \
         prod_bundle_page(server.base_url, port, entry='/studio', config=config, drop_first_post_projects=True) as (page, proxy_state):
        page.on('pageerror', lambda error: browser_errors.append(str(error)))
        with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
            page.get_by_role('button', name='조직 계정으로 로그인').click()

        page.get_by_test_id('open-create-project-btn').click()
        expect(page.get_by_test_id('project-create-modal')).to_be_visible()
        page.get_by_test_id('project-code-input').fill('INVALID CODE')
        page.get_by_test_id('project-display-name-input').fill(project_name)
        page.get_by_test_id('project-submit-btn').click()
        expect(page.get_by_test_id('project-create-error')).to_be_visible()

        page.get_by_test_id('project-code-input').fill(project_code)
        with page.expect_response(lambda r: r.url.endswith('/v1/projects') and r.request.method == 'POST') as first_post:
            page.get_by_test_id('project-submit-btn').click()
        assert first_post.value.status == 502
        expect(page.get_by_test_id('project-create-error')).to_be_visible()

        with page.expect_response(lambda r: r.url.endswith('/v1/projects') and r.request.method == 'POST') as retry_post:
            page.get_by_test_id('project-submit-btn').click()
        assert retry_post.value.status == 201
        created_project_id = retry_post.value.json()['projectId']
        expect(page.get_by_test_id('project-create-modal')).to_have_count(0)

        assert proxy_state['dropped_post_projects'] == 1
        assert len(proxy_state['post_project_keys']) == 2
        assert proxy_state['post_project_keys'][0] == proxy_state['post_project_keys'][1]
        with psycopg.connect(a.e.owner) as conn:
            rows = conn.execute(
                'SELECT project_id FROM public.projects WHERE tenant_id=%s AND code=%s',
                (a.e.tenant, project_code),
            ).fetchall()
            assert rows == [(created_project_id,)]

    assert not browser_errors


def test_workspace_create_and_503_without_storage(studio_business, tmp_path):
    from playwright.sync_api import expect

    a = studio_business
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    browser_errors = []
    project_code = 'e2e-wsp-' + secrets.token_hex(4)
    project_name = 'Workspace Storage E2E Project'

    with synthetic_idp_for(a.jwt, origin, actor='alice') as (config, _obs), \
         running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], with_workspace_storage=False) as server, \
         prod_bundle_page(server.base_url, port, entry='/studio', config=config) as (page, _proxy):
        page.on('pageerror', lambda error: browser_errors.append(str(error)))
        with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
            page.get_by_role('button', name='조직 계정으로 로그인').click()

        page.get_by_test_id('open-create-project-btn').click()
        page.get_by_test_id('project-code-input').fill(project_code)
        page.get_by_test_id('project-display-name-input').fill(project_name)
        with page.expect_response(lambda r: r.url.endswith('/v1/projects') and r.request.method == 'POST') as proj_post:
            page.get_by_test_id('project-submit-btn').click()
        assert proj_post.value.status == 201
        expect(page.get_by_test_id('project-create-modal')).to_have_count(0)

        page.get_by_test_id('header-tab-workspaces').click()
        page.get_by_test_id('workspace-create-open-btn').click()
        page.get_by_test_id('workspace-name-input').fill('e2e-storage-wsp')
        with page.expect_response(lambda r: r.url.endswith('/workspaces') and r.request.method == 'POST') as wsp_post:
            page.get_by_test_id('workspace-submit-btn').click()
        assert wsp_post.value.status == 201
        wsp_id = wsp_post.value.json()['workspaceId']
        assert wsp_post.value.json()['status'] == 'provisioning'

        expect(page.get_by_test_id(f'wsp-status-{wsp_id}')).to_have_text('프로비저닝 중 (Provisioning)')
        expect(page.get_by_test_id(f'wsp-retry-owner-note-{wsp_id}')).to_contain_text('소유자(owner)')
        with page.expect_response(lambda r: r.url.endswith(f'/workspaces/{wsp_id}/status') and r.request.method == 'PUT') as fail_ready:
            page.get_by_test_id(f'wsp-retry-ready-{wsp_id}').click()
        assert fail_ready.value.status == 503
        expect(page.get_by_test_id(f'wsp-retry-error-{wsp_id}')).to_contain_text('[SYS-0003]')
        with psycopg.connect(a.e.owner) as conn:
            assert conn.execute(
                'SELECT status FROM public.workspaces WHERE tenant_id=%s AND workspace_id=%s',
                (a.e.tenant, wsp_id),
            ).fetchone() == ('provisioning',)

    assert not browser_errors


def test_workspace_ready_recovery_with_configured_storage(studio_business, tmp_path):
    from playwright.sync_api import expect

    a = studio_business
    wsp_id = business_id('workspace')
    with psycopg.connect(a.e.owner) as conn:
        alice_user = conn.execute(
            'SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s',
            (a.e.tenant, a.jwt.subject('alice')),
        ).fetchone()[0]
        conn.execute(
            "UPDATE public.project_members SET role_code='owner' WHERE tenant_id=%s AND project_id=%s AND user_id=%s",
            (a.e.tenant, a.e.project, alice_user),
        )
        conn.execute(
            "INSERT INTO public.workspaces(workspace_id,tenant_id,project_id,name,status,created_by_user_id,created_at) "
            "VALUES(%s,%s,%s,'e2e-recover-wsp','provisioning',%s,now())",
            (wsp_id, a.e.tenant, a.e.project, alice_user),
        )

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    browser_errors = []

    with synthetic_idp_for(a.jwt, origin, actor='alice') as (config, _obs), \
         running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], with_workspace_storage=True) as server, \
         prod_bundle_page(server.base_url, port, entry='/studio', config=config) as (page, _proxy):
        page.on('pageerror', lambda error: browser_errors.append(str(error)))
        with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
            page.get_by_role('button', name='조직 계정으로 로그인').click()
        page.get_by_test_id('header-tab-workspaces').click()
        expect(page.get_by_test_id(f'wsp-retry-ready-{wsp_id}')).to_be_visible()
        with page.expect_response(lambda r: r.url.endswith(f'/workspaces/{wsp_id}/status') and r.request.method == 'PUT') as ok_ready:
            page.get_by_test_id(f'wsp-retry-ready-{wsp_id}').click()
        assert ok_ready.value.status == 200
        assert ok_ready.value.json()['status'] == 'ready'
        expect(page.get_by_test_id(f'wsp-status-{wsp_id}')).to_have_text('준비 완료 (Ready)')
        expect(page.get_by_test_id(f'wsp-readiness-note-{wsp_id}')).to_contain_text('상태: 준비 완료(ready)')
        with psycopg.connect(a.e.owner) as conn:
            assert conn.execute(
                'SELECT status FROM public.workspaces WHERE tenant_id=%s AND workspace_id=%s',
                (a.e.tenant, wsp_id),
            ).fetchone() == ('ready',)

    assert not browser_errors


def test_unauthorized_user_sees_auth_project_scope_korean_and_disabled_model_deploy(studio_business, tmp_path):
    from playwright.sync_api import expect

    a = studio_business
    wsp_id = business_id('workspace')
    with psycopg.connect(a.e.owner) as conn:
        requester_user = conn.execute(
            'SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s',
            (a.e.tenant, a.jwt.subject('requester')),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO public.workspaces(workspace_id,tenant_id,project_id,name,status,created_by_user_id,created_at) "
            "VALUES(%s,%s,%s,'non-owner-wsp','provisioning',%s,now())",
            (wsp_id, a.e.tenant, a.e.project, requester_user),
        )

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    browser_errors = []

    # requester has role_code='operator' (not owner, canApprove=false)
    with synthetic_idp_for(a.jwt, origin, actor='requester') as (config, _obs), \
         running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], with_workspace_storage=True) as server, \
         prod_bundle_page(server.base_url, port, entry='/studio', config=config) as (page, _proxy):
        page.on('pageerror', lambda error: browser_errors.append(str(error)))
        with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
            page.get_by_role('button', name='조직 계정으로 로그인').click()

        page.get_by_test_id('header-tab-workspaces').click()
        expect(page.get_by_test_id(f'wsp-retry-owner-note-{wsp_id}')).to_contain_text('소유자(owner)')
        with page.expect_response(lambda r: r.url.endswith(f'/workspaces/{wsp_id}/status') and r.request.method == 'PUT') as denied:
            page.get_by_test_id(f'wsp-retry-ready-{wsp_id}').click()
        assert denied.value.status == 403
        err_box = page.get_by_test_id(f'wsp-retry-error-{wsp_id}')
        expect(err_box).to_contain_text('[AUTH-PROJECT-SCOPE]')
        expect(err_box).to_contain_text('권한이 없습니다.')
        expect(err_box).not_to_contain_text('NET-0403')

        # Non-approver (canApprove=false) sees model deploy button disabled from real /v1/projects
        page.get_by_test_id('header-tab-mlops').click()
        expect(page.get_by_text('Accuracy ≥ 85.0%')).to_have_count(0)
        page.get_by_test_id('tab-deploy').click()
        page.get_by_test_id('input-model-id').fill('mdl_01TEST000000000000000000')
        page.get_by_test_id('input-version').fill('1.0.0')
        page.get_by_test_id('input-deploy-approval-id').fill('apv_01TEST000000000000000000')
        expect(page.get_by_test_id('btn-record-deployment')).to_be_disabled()
        expect(page.get_by_text('승인 권한(canApprove)이 필요한 작업입니다.').first).to_be_visible()

    assert not browser_errors


def _seed_released_model_version(a, *, name='e2e-classifier', version='1.0.0', seed_bytes=b'e2e-released-model-weights'):
    now = dt.datetime.now(dt.timezone.utc)
    model_id = business_id('model')
    version_id = business_id('model_version')
    content_sha = hashlib.sha256(seed_bytes).hexdigest()
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "INSERT INTO public.models(model_id,tenant_id,project_id,name,created_at) VALUES(%s,%s,%s,%s,%s)",
            (model_id, a.e.tenant, a.e.project, name, now),
        )
        measurement_id = insert_measurement_psycopg(
            conn,
            tenant_id=a.e.tenant,
            model_version_id=version_id,
            sha256=content_sha,
            byte_size=4096,
            project_id=a.e.project,
            observed_at=now - dt.timedelta(minutes=1),
        )
        conn.execute(
            "INSERT INTO public.model_versions(model_version_id,tenant_id,model_id,version,stage,content_sha256,"
            "byte_size,uri,verified_at,verified_measurement_id,retention_pinned_until,created_at) "
            "VALUES(%s,%s,%s,%s,'released',%s,4096,%s,%s,%s,%s,%s)",
            (
                version_id,
                a.e.tenant,
                model_id,
                version,
                content_sha,
                f'inv://models/{name}@{version}',
                now,
                measurement_id,
                now + dt.timedelta(days=365),
                now,
            ),
        )
    return model_id, version_id, content_sha


def test_three_account_model_deployment_approval_and_idempotent_record_in_postgres(studio_business, tmp_path):
    """0083 full 3-person flow in real Chromium + real server + real PG16:
    - requester ALSO has canApprove and reloads in a brand-new tab -> server isRequester hides vote button
    - alice votes under +2h PC clock skew and reloads in a brand-new tab -> server hasVoted hides vote button
    - bob votes under -2h PC clock skew and retries after 502 response loss -> 1 row in PostgreSQL
    """
    from playwright.sync_api import expect

    a = studio_business
    model_id, version_id, content_sha = _seed_released_model_version(a)

    # Grant requester BOTH can_request and can_approve so fresh-tab reload proves server isRequester hides the vote button.
    req_subject = a.jwt.subject('requester')
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "UPDATE public.project_members SET role_code='approver' "
            "WHERE tenant_id=%s AND project_id=%s AND user_id=("
            "  SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s"
            ")",
            (a.e.tenant, a.e.project, a.e.tenant, req_subject),
        )
        conn.execute(
            "UPDATE inv.project_grants SET can_approve=true "
            "WHERE tenant_id=%s AND project_id=%s AND subject_id=%s",
            (a.e.tenant, a.e.project, req_subject),
        )

    ports = []
    for _ in range(3):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            ports.append(sock.getsockname()[1])
    origins = [f'http://127.0.0.1:{p}' for p in ports]
    browser_errors = []

    try:
      with running_business_server(a.e, tmp_path, a.jwt, allowed_origins=origins, with_workspace_storage=False) as server:
        # 1. Account 1 (requester, canRequest=true AND canApprove=true): requests deployment approval,
        #    then opens a brand-new tab and loads the approval by ID -> server isRequester=true STILL hides vote button!
        with synthetic_idp_for(a.jwt, origins[0], actor='requester') as (config0, _obs0), \
             prod_bundle_page(server.base_url, ports[0], entry='/studio', config=config0) as (page, _proxy0):
            page.on('pageerror', lambda error: browser_errors.append(str(error)))
            with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
                page.get_by_role('button', name='조직 계정으로 로그인').click()

            page.get_by_test_id('header-tab-mlops').click()
            expect(page.get_by_test_id('lineage-deploy-btn')).to_have_count(0)
            expect(page.get_by_text('게이트 배포 시도')).to_have_count(0)

            page.get_by_test_id('tab-deploy').click()
            expect(page.get_by_test_id('deploy-record-only-notice')).to_contain_text(
                '기록만 남기며 실제 장비에 모델을 설치하거나 실행 허가를 발행하지 않습니다.'
            )
            page.get_by_test_id('input-model-id').fill(model_id)
            page.get_by_test_id('input-version').fill('1.0.0')
            page.get_by_test_id('select-deploy-environment').select_option('staging')
            page.get_by_test_id('input-deploy-content-sha256').fill(content_sha)

            with page.expect_response(
                lambda r: r.url.endswith('/deployment-approvals') and r.request.method == 'POST'
            ) as req_resp:
                page.get_by_test_id('btn-request-deployment-approval').click()
            assert req_resp.value.status == 201, req_resp.value.text()
            req_body = req_resp.value.json()
            approval_id = req_body['approvalId']
            assert req_body['isRequester'] is True
            assert req_body['hasVoted'] is False
            assert 240 <= req_body['remainingSeconds'] <= 300

            expect(page.get_by_test_id('deploy-approval-id-value')).to_have_text(approval_id)
            expect(page.get_by_test_id('deploy-approval-vote-count')).to_contain_text('0 / 2')
            expect(page.get_by_test_id('deploy-approval-remaining-time')).to_contain_text('유효 5분')
            expect(page.get_by_test_id('deploy-approval-requester-self-notice')).to_be_visible()
            expect(page.get_by_test_id('btn-vote-deployment-approval')).to_have_count(0)
            expect(page.get_by_test_id('btn-record-deployment')).to_be_disabled()

            # Open a brand-new tab (fresh React state) as the same requester with canApprove=true
            req_tab2 = page.context.new_page()
            req_tab2.on('pageerror', lambda error: browser_errors.append(str(error)))
            req_tab2.goto(f'http://127.0.0.1:{ports[0]}/studio')
            with req_tab2.expect_response(lambda r: r.url.endswith('/v1/projects')):
                req_tab2.get_by_role('button', name='조직 계정으로 로그인').click()
            req_tab2.get_by_test_id('header-tab-mlops').click()
            req_tab2.get_by_test_id('tab-deploy').click()
            req_tab2.get_by_test_id('input-model-id').fill(model_id)
            req_tab2.get_by_test_id('input-version').fill('1.0.0')
            req_tab2.get_by_test_id('input-deploy-approval-id').fill(approval_id)
            with req_tab2.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}') and r.request.method == 'GET'
            ) as req_reload:
                req_tab2.get_by_test_id('btn-load-deployment-approval').click()
            assert req_reload.value.status == 200
            assert req_reload.value.json()['isRequester'] is True
            assert req_reload.value.json()['hasVoted'] is False
            expect(req_tab2.get_by_test_id('deploy-approval-requester-self-notice')).to_be_visible()
            expect(req_tab2.get_by_test_id('btn-vote-deployment-approval')).to_have_count(0)

        # 2. Account 2 (alice, Approver 1) with PC clock skewed +2 HOURS AHEAD:
        #    Must still see ~5m remaining (NOT expired), vote 1/2, and on brand-new tab reload see hasVoted=true & no vote button.
        with synthetic_idp_for(a.jwt, origins[1], actor='alice') as (config1, _obs1), \
             prod_bundle_page(
                 server.base_url, ports[1], entry='/studio', config=config1, clock_skew_ms=2 * 60 * 60 * 1000
             ) as (page, _proxy1):
            page.on('pageerror', lambda error: browser_errors.append(str(error)))
            with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
                page.get_by_role('button', name='조직 계정으로 로그인').click()

            page.get_by_test_id('header-tab-mlops').click()
            page.get_by_test_id('tab-deploy').click()
            page.get_by_test_id('input-model-id').fill(model_id)
            page.get_by_test_id('input-version').fill('1.0.0')
            page.get_by_test_id('input-deploy-approval-id').fill(approval_id)

            with page.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}') and r.request.method == 'GET'
            ) as load1:
                page.get_by_test_id('btn-load-deployment-approval').click()
            assert load1.value.status == 200
            load1_body = load1.value.json()
            assert load1_body['isRequester'] is False
            assert load1_body['hasVoted'] is False
            expect(page.get_by_test_id('deploy-approval-vote-count')).to_contain_text('0 / 2')
            expect(page.get_by_test_id('deploy-approval-remaining-time')).to_contain_text('서버 기준')
            expect(page.get_by_test_id('deploy-approval-remaining-time')).not_to_contain_text('0분 00초')

            with page.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}/votes') and r.request.method == 'POST'
            ) as vote1:
                page.get_by_test_id('btn-vote-deployment-approval').click()
            assert vote1.value.status == 201
            assert vote1.value.json()['voteCount'] == 1
            assert vote1.value.json()['hasVoted'] is True
            expect(page.get_by_test_id('deploy-approval-vote-count')).to_contain_text('1 / 2')
            expect(page.get_by_test_id('btn-record-deployment')).to_be_disabled()

            # Brand-new tab for alice: server hasVoted=true hides vote button
            alice_tab2 = page.context.new_page()
            alice_tab2.on('pageerror', lambda error: browser_errors.append(str(error)))
            alice_tab2.goto(f'http://127.0.0.1:{ports[1]}/studio')
            with alice_tab2.expect_response(lambda r: r.url.endswith('/v1/projects')):
                alice_tab2.get_by_role('button', name='조직 계정으로 로그인').click()
            alice_tab2.get_by_test_id('header-tab-mlops').click()
            alice_tab2.get_by_test_id('tab-deploy').click()
            alice_tab2.get_by_test_id('input-model-id').fill(model_id)
            alice_tab2.get_by_test_id('input-version').fill('1.0.0')
            alice_tab2.get_by_test_id('input-deploy-approval-id').fill(approval_id)
            with alice_tab2.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}') and r.request.method == 'GET'
            ) as alice_reload:
                alice_tab2.get_by_test_id('btn-load-deployment-approval').click()
            assert alice_reload.value.status == 200
            assert alice_reload.value.json()['hasVoted'] is True
            expect(alice_tab2.get_by_test_id('deploy-approval-voted-notice')).to_be_visible()
            expect(alice_tab2.get_by_test_id('btn-vote-deployment-approval')).to_have_count(0)

        # 3. Account 3 (bob, Approver 2) with PC clock skewed -2 HOURS BEHIND:
        #    Must still show ~5m remaining (NOT 125m), vote 2/2, then record deployment with 502 retry -> 1 row in PG!
        with synthetic_idp_for(a.jwt, origins[2], actor='bob') as (config2, _obs2), \
             prod_bundle_page(
                 server.base_url,
                 ports[2],
                 entry='/studio',
                 config=config2,
                 drop_first_post_deployments=True,
                 clock_skew_ms=-2 * 60 * 60 * 1000,
             ) as (page, proxy2):
            page.on('pageerror', lambda error: browser_errors.append(str(error)))
            with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
                page.get_by_role('button', name='조직 계정으로 로그인').click()

            page.get_by_test_id('header-tab-mlops').click()
            page.get_by_test_id('tab-deploy').click()
            page.get_by_test_id('input-model-id').fill(model_id)
            page.get_by_test_id('input-version').fill('1.0.0')
            page.get_by_test_id('input-deploy-approval-id').fill(approval_id)

            with page.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}') and r.request.method == 'GET'
            ) as load2:
                page.get_by_test_id('btn-load-deployment-approval').click()
            assert load2.value.status == 200
            expect(page.get_by_test_id('deploy-approval-vote-count')).to_contain_text('1 / 2')
            rem_text = page.get_by_test_id('deploy-approval-remaining-time').inner_text()
            assert '124분' not in rem_text and '125분' not in rem_text and ('4분' in rem_text or '5분' in rem_text), rem_text

            with page.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}/votes') and r.request.method == 'POST'
            ) as vote2:
                page.get_by_test_id('btn-vote-deployment-approval').click()
            assert vote2.value.status == 201
            assert vote2.value.json()['voteCount'] == 2
            expect(page.get_by_test_id('deploy-approval-vote-count')).to_contain_text('2 / 2')

            deploy_btn = page.get_by_test_id('btn-record-deployment')
            expect(deploy_btn).to_be_enabled()
            expect(page.get_by_test_id('deploy-record-only-notice')).to_be_visible()

            with page.expect_response(
                lambda r: r.url.endswith('/deployments') and r.request.method == 'POST'
            ) as first_deploy:
                deploy_btn.click()
            assert first_deploy.value.status == 502
            expect(page.get_by_test_id('deploy-approval-error')).to_contain_text('Idempotency-Key')

            with page.expect_response(
                lambda r: r.url.endswith('/deployments') and r.request.method == 'POST'
            ) as retry_deploy:
                deploy_btn.click()
            assert retry_deploy.value.status == 201, retry_deploy.value.text()
            deployment_id = retry_deploy.value.json()['deploymentId']
            expect(page.get_by_test_id('registry-deploy-success')).to_contain_text(deployment_id)

            assert proxy2['dropped_post_deployments'] == 1
            assert len(proxy2['post_deployment_keys']) == 2
            assert proxy2['post_deployment_keys'][0] == proxy2['post_deployment_keys'][1]
    finally:
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "UPDATE public.project_members SET role_code='operator' "
                "WHERE tenant_id=%s AND project_id=%s AND user_id=("
                "  SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s"
                ")",
                (a.e.tenant, a.e.project, a.e.tenant, req_subject),
            )
            conn.execute(
                "UPDATE inv.project_grants SET can_approve=false "
                "WHERE tenant_id=%s AND project_id=%s AND subject_id=%s",
                (a.e.tenant, a.e.project, req_subject),
            )

    with psycopg.connect(a.e.owner) as conn:
        rows = conn.execute(
            'SELECT deployment_id, environment, status, approval_id, deployed_digest '
            'FROM public.deployments WHERE tenant_id=%s AND model_version_id=%s',
            (a.e.tenant, version_id),
        ).fetchall()
        assert rows == [(deployment_id, 'staging', 'active', approval_id, content_sha)]
        uses = conn.execute(
            'SELECT approval_id, deployment_id FROM inv.deployment_uses WHERE tenant_id=%s AND approval_id=%s',
            (a.e.tenant, approval_id),
        ).fetchall()
        assert uses == [(approval_id, deployment_id)]
        voters = {
            r[0]
            for r in conn.execute(
                'SELECT voter FROM public.deployment_votes WHERE tenant_id=%s AND approval_id=%s',
                (a.e.tenant, approval_id),
            ).fetchall()
        }
        assert voters == {a.jwt.subject('alice'), a.jwt.subject('bob')}

    assert not browser_errors


def test_expired_and_denied_model_deployment_approvals_show_korean_reasons(studio_business, tmp_path):
    """Expired 0083 approval and mismatched digest show clear Korean refusal reasons in real Chromium."""
    from playwright.sync_api import expect

    a = studio_business
    model_id, _version_id, content_sha = _seed_released_model_version(
        a, name='e2e-expiry-model', version='2.0.0', seed_bytes=b'e2e-expiry-model-weights'
    )

    ports = []
    for _ in range(2):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            ports.append(sock.getsockname()[1])
    origins = [f'http://127.0.0.1:{p}' for p in ports]
    browser_errors = []

    with running_business_server(a.e, tmp_path, a.jwt, allowed_origins=origins, with_workspace_storage=False) as server:
        with synthetic_idp_for(a.jwt, origins[0], actor='requester') as (config0, _obs0), \
             prod_bundle_page(server.base_url, ports[0], entry='/studio', config=config0) as (page, _proxy0):
            page.on('pageerror', lambda error: browser_errors.append(str(error)))
            with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
                page.get_by_role('button', name='조직 계정으로 로그인').click()

            page.get_by_test_id('header-tab-mlops').click()
            page.get_by_test_id('tab-deploy').click()
            page.get_by_test_id('input-model-id').fill(model_id)
            page.get_by_test_id('input-version').fill('2.0.0')

            # Wrong digest -> 409 GRAPH-0002 -> Korean digest mismatch message
            page.get_by_test_id('input-deploy-content-sha256').fill('f' * 64)
            with page.expect_response(
                lambda r: r.url.endswith('/deployment-approvals') and r.request.method == 'POST'
            ) as bad_digest:
                page.get_by_test_id('btn-request-deployment-approval').click()
            assert bad_digest.value.status == 409
            expect(page.get_by_test_id('deploy-approval-error')).to_contain_text('[GRAPH-0002]')
            expect(page.get_by_test_id('deploy-approval-error')).to_contain_text('다이제스트')

            # Valid digest -> 201
            page.get_by_test_id('input-deploy-content-sha256').fill(content_sha)
            with page.expect_response(
                lambda r: r.url.endswith('/deployment-approvals') and r.request.method == 'POST'
            ) as ok_req:
                page.get_by_test_id('btn-request-deployment-approval').click()
            assert ok_req.value.status == 201
            approval_id = ok_req.value.json()['approvalId']

        # Force expiration in PostgreSQL (respecting 0083 CHECK: expires_at > created_at AND <= created_at + 5m)
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "UPDATE public.deployment_approvals "
                "SET created_at = now() - interval '6 minutes', "
                "    expires_at = now() - interval '2 minutes' "
                "WHERE tenant_id=%s AND approval_id=%s",
                (a.e.tenant, approval_id),
            )

        with synthetic_idp_for(a.jwt, origins[1], actor='alice') as (config1, _obs1), \
             prod_bundle_page(server.base_url, ports[1], entry='/studio', config=config1) as (page, _proxy1):
            page.on('pageerror', lambda error: browser_errors.append(str(error)))
            with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
                page.get_by_role('button', name='조직 계정으로 로그인').click()

            page.get_by_test_id('header-tab-mlops').click()
            page.get_by_test_id('tab-deploy').click()
            page.get_by_test_id('input-model-id').fill(model_id)
            page.get_by_test_id('input-version').fill('2.0.0')
            page.get_by_test_id('input-deploy-approval-id').fill(approval_id)
            with page.expect_response(
                lambda r: r.url.endswith(f'/deployment-approvals/{approval_id}') and r.request.method == 'GET'
            ) as expired_load:
                page.get_by_test_id('btn-load-deployment-approval').click()
            assert expired_load.value.status == 409
            expect(page.get_by_test_id('deploy-approval-error')).to_contain_text('[GRAPH-0002]')
            expect(page.get_by_test_id('deploy-approval-error')).to_contain_text('만료')

    assert not browser_errors
