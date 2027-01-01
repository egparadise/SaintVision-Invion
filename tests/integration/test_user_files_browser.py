"""Project files through the real portal: Chromium, configured server, PostgreSQL and MinIO.

Nothing is intercepted. This needs a server with migration 0084 and an S3 bucket, so it runs only
in the lane that provides both. No device is contacted.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
import re
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import psycopg
import pytest

from test_approval_browser import ROOT, browser_page
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business, synthetic_idp  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv('INV_BROWSER_TEST') != '1' or not os.getenv('INV_TEST_OBJECT_STORE'),
    reason='Browser lane with a disposable object store required',
)]
PART = 16 * 1024 * 1024


def rows(a, statement, *parameters):
    with psycopg.connect(a.e.owner) as conn:
        cursor = conn.execute(statement, parameters)
        return cursor.fetchall() if cursor.description else None


def linked(a):
    return rows(a, "SELECT count(*) FROM inv.user_upload_parts WHERE tenant_id=%s AND phase='linked'", a.e.tenant)[0][0]


def uploads(a):
    return rows(a, 'SELECT state,size_bytes,content_hash FROM inv.user_uploads WHERE tenant_id=%s', a.e.tenant)


def maintain(a, tmp_path):
    """The product's own scheduled job; the server refuses to start uploads without a recent run."""
    store = tmp_path / 'store.json'
    store.write_text(os.environ['INV_TEST_OBJECT_STORE'], encoding='utf-8')
    done = subprocess.run(
        [sys.executable, 'tools/maintain_user_uploads.py', '--tenant', str(a.e.tenant),
         '--epoch', str(a.e.epoch), '--object-store', str(store)],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
        env={**os.environ, 'INV_DATABASE_URL': a.e.runtime,
             'PYTHONPATH': os.pathsep.join(str(ROOT / p) for p in ('src', 'services/control-plane/src'))})
    assert done.stdout and json.loads(done.stdout)['errors'] == 0, done.stderr


@contextmanager
def configured_server(a, tmp_path, origin):
    """The production factory with its real object-store settings."""
    config = tmp_path / 'api.json'
    config.write_text(json.dumps({
        'identity': {'tenant_id': a.e.tenant, 'issuer': a.jwt.issuer, 'audience': a.jwt.audience,
                     'client_ids': ['synthetic-web'], 'jwks_file': str(a.jwt.path)},
        'allowedOrigins': [origin], 'business': True,
        'userUploads': True,
        'configurationReadiness': {'objectStore': json.loads(os.environ['INV_TEST_OBJECT_STORE'])},
    }), encoding='utf-8')
    config.chmod(0o600)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, '-m', 'uvicorn', 'saintvision.server:create_app', '--factory',
         '--host', '127.0.0.1', '--port', str(port), '--no-access-log', '--no-proxy-headers'],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, 'INV_API_CONFIG': str(config), 'INV_RUNTIME_DSN': a.e.runtime,
             'INV_RECOVERY_EPOCH': a.e.epoch,
             'PYTHONPATH': os.pathsep.join(str(ROOT / p) for p in ('src', 'services/control-plane/src'))})
    base = f'http://127.0.0.1:{port}'
    try:
        for _ in range(100):
            assert process.poll() is None, 'Configured server exited before liveness'
            try:
                if httpx.get(base + '/healthz', trust_env=False, timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(.1)
        else:
            pytest.fail('Configured server did not become live')
        yield base
    finally:
        process.terminate()
        process.wait(timeout=15)


@contextmanager
def explorer(a, tmp_path, *, max_bytes, max_active=1):
    """Yield ``open_files(actor)``: a full login, then the file screen of the portal or the desktop."""
    from playwright.sync_api import expect
    rows(a, 'INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)', a.e.tenant, a.e.project, max_bytes)
    rows(a, 'INSERT INTO inv.user_upload_limits VALUES(%s,%s,%s)', a.e.tenant, max_active, max_bytes)
    maintain(a, tmp_path)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    who = {}
    identity = SimpleNamespace(token=lambda _subject, claims=None: a.jwt.token(who['actor'], claims=claims))
    with synthetic_idp(identity, origin) as (config, _), configured_server(a, tmp_path, origin) as base, \
         browser_page(base, port, entry='/studio', config=config) as first:
        browser, errors = first.context.browser, []

        def open_files(actor, desktop=False):
            who['actor'] = actor
            maintain(a, tmp_path)
            page = browser.new_context(viewport={'width': 1600, 'height': 1200}).new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script('window.__SAINTVISION_CONFIG__ = ' + json.dumps(config))
            page.goto(origin + '/studio')
            with page.expect_response(lambda r: r.url.endswith('/v1/session')) as session:
                page.get_by_role('button', name='조직 계정으로 로그인').click()
            assert session.value.json()['subjectId'] == a.jwt.subject(actor)
            if desktop:
                page.get_by_role('button', name='Web Desktop').click()
                page.get_by_role('button', name='실행 또는 활성화: inv:// 파일', exact=True).click()
            else:
                page.get_by_test_id('header-tab-files').click()
            expect(page.get_by_test_id('inv-user-files-panel')).to_be_visible()
            return page

        yield open_files
        assert not errors


def watch(page):
    seen = []
    page.on('request', lambda r: seen.append(f'{r.method} {r.url.split("/storage")[-1]}')
            if '/storage/' in r.url and r.method != 'GET' else None)
    return seen


def sent_parts(seen):
    return [int(call.rsplit('/', 1)[1]) for call in seen if call.startswith('PUT ')]


def answer_folder_dialog(page):
    """The native dialog cannot be driven; the folder it returns is a real one on the browser's own disk."""
    page.evaluate("() => { window.showDirectoryPicker = () => navigator.storage.getDirectory() }")


def put_own_file(page, name):
    page.evaluate("""async (name) => {
      const root = await navigator.storage.getDirectory();
      const output = await (await root.getFileHandle(name, { create: true })).createWritable();
      await output.write('my own file');
      await output.close();
    }""", name)


def saved_files(page):
    return page.evaluate("""async () => {
      const found = {};
      for await (const [name, handle] of (await navigator.storage.getDirectory()).entries()) {
        const bytes = await (await handle.getFile()).arrayBuffer();
        const digest = await crypto.subtle.digest('SHA-256', bytes);
        found[name] = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
      }
      return found;
    }""")


def stop_after_first_part(page, path):
    """Press the screen's own stop button the moment part 0 is answered; loopback is that fast."""
    page.evaluate("""() => new PerformanceObserver((list, observer) => {
      if (!list.getEntries().some((entry) => entry.name.endsWith('/parts/0'))) return;
      observer.disconnect();
      document.querySelector('[data-testid="user-upload-stop"]').click();
    }).observe({ entryTypes: ['resource'] })""")
    page.get_by_test_id('user-file-input').set_input_files(path)
    page.get_by_test_id('user-upload-resume').wait_for()


def test_file_is_uploaded_resumed_after_a_new_login_listed_and_downloaded(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    path = tmp_path / '흉부 검사 <1>.bin' if os.name != 'nt' else tmp_path / 'scan.bin'
    size = PART * 7 + 12345
    path.write_bytes(os.urandom(size))
    digest = sha256(path.read_bytes()).hexdigest()
    with explorer(a, tmp_path, max_bytes=size + 100) as open_files:
        page = open_files('requester')
        expect(page.get_by_test_id('user-files-empty')).to_be_visible()
        stop_after_first_part(page, path)
        page.close()
        time.sleep(1)  # A PUT that was already received may still be stored.
        before = linked(a)
        assert 1 <= before < 8 and [u[0] for u in uploads(a)] == ['uploading']

        # A new login keeps nothing from the first one; the only slot is taken by this upload.
        page = open_files('requester', desktop=True)
        kept = page.evaluate('JSON.stringify([{...localStorage}, {...sessionStorage}])')
        upload_id = str(rows(a, 'SELECT upload_id FROM inv.user_uploads WHERE tenant_id=%s', a.e.tenant)[0][0])
        assert upload_id not in kept and path.name not in kept, kept
        seen = watch(page)
        page.get_by_test_id('user-file-input').set_input_files(path)
        expect(page.get_by_test_id('user-upload-problem')).to_contain_text('동시에 올릴 수 있는 건수')
        assert seen == []
        page.get_by_test_id('user-upload-resume').click()
        expect(page.get_by_test_id('user-upload')).to_have_attribute('data-phase', 'ready', timeout=120_000)
        assert sent_parts(seen) == list(range(before, 8))
        assert uploads(a) == [('ready', size, digest)]

        listed = page.get_by_test_id('user-files-list')
        expect(listed).to_contain_text(path.name)
        expect(listed).to_contain_text(digest)
        expect(listed.get_by_test_id('storage-origin-server')).to_be_visible()
        # Without the save dialog the browser keeps the file in memory, and the screen says so.
        page.evaluate('delete Window.prototype.showDirectoryPicker; delete window.showDirectoryPicker')
        page.get_by_test_id('user-files-refresh').click()
        expect(listed).to_contain_text('메모리를 약 112 MiB')
        with page.expect_download(timeout=120_000) as download:
            listed.get_by_role('button', name='내려받기').click()
        assert sha256(download.value.path().read_bytes()).hexdigest() == digest
        # With it the bytes go straight to a new file in the chosen folder.
        answer_folder_dialog(page)
        page.get_by_test_id('user-files-refresh').click()
        expect(listed).not_to_contain_text('메모리를')
        # The person already has a file of that name: a stopped download leaves it as it was.
        shown = re.sub(r'[<>]', '_', path.name)
        put_own_file(page, shown)
        own = {shown: sha256(b'my own file').hexdigest()}
        listed.get_by_role('button', name='내려받기').click()
        listed.get_by_role('button', name='중단').click()
        expect(listed).to_contain_text('내려받기를 중단했습니다')
        assert saved_files(page) == own
        # So does a finished one, which gets a name of its own.
        listed.get_by_role('button', name='내려받기').click()
        expect(listed).to_contain_text('등록된 값과 같습니다', timeout=120_000)
        assert saved_files(page) == {**own, shown.replace('.bin', ' (1).bin'): digest}
        uri = re.search(r'inv://files/\S{36}/\S{36}', listed.inner_text())[0]
        page.get_by_label('파일 URI', exact=True).fill(uri)
        page.get_by_role('button', name='조회', exact=True).click()
        expect(page.get_by_test_id('inv-found-user-file')).to_contain_text(path.name)
        (ROOT / '.work').mkdir(exist_ok=True)
        page.screenshot(path=str(ROOT / '.work/user-files-browser.png'))

        # Choosing the finished file again must not store it twice.
        rows(a, 'UPDATE inv.user_upload_limits SET max_bytes=%s WHERE tenant_id=%s', size * 3, a.e.tenant)
        rows(a, 'UPDATE inv.storage_budgets SET quota_bytes=%s WHERE tenant_id=%s', size * 3, a.e.tenant)
        seen.clear()
        page.get_by_test_id('user-file-input').set_input_files(path)
        expect(page.get_by_test_id('user-upload-note')).to_contain_text('이미 올라가 있어', timeout=60_000)
        assert not sent_parts(seen) and len(uploads(a)) == 1


def test_file_over_the_server_limit_is_refused_without_a_request(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    path = tmp_path / 'large.bin'
    path.write_bytes(b'x' * 2000)
    with explorer(a, tmp_path, max_bytes=1000) as open_files:
        page = open_files('requester')
        seen = watch(page)
        page.get_by_test_id('user-file-input').set_input_files(path)
        expect(page.get_by_test_id('user-upload-problem')).to_contain_text('남은 저장 공간이 1000 바이트')
        assert seen == [] and uploads(a) == []


def test_cancel_and_lost_permission_end_an_unfinished_upload(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    path = tmp_path / 'scan.bin'
    path.write_bytes(os.urandom(PART * 7))
    with explorer(a, tmp_path, max_bytes=PART * 20, max_active=2) as open_files:
        page = open_files('requester')
        stop_after_first_part(page, path)
        page.get_by_test_id('user-upload-cancel').click()
        expect(page.get_by_test_id('user-upload')).to_have_attribute('data-phase', 'cancelled')
        assert [u[0] for u in uploads(a)] == ['cancelled']

        # The same file starts a new upload after a cancelled one.
        stop_after_first_part(page, path)
        time.sleep(1)
        before = linked(a)
        rows(a, 'UPDATE inv.project_grants SET enabled=false WHERE tenant_id=%s AND subject_id=%s',
             a.e.tenant, a.jwt.subject('requester'))
        seen = watch(page)
        page.get_by_test_id('user-upload-resume').click()
        expect(page.get_by_test_id('user-upload-problem')).to_contain_text('[403 AUTH-0030]')
        assert not sent_parts(seen) and linked(a) == before
        assert sorted(u[0] for u in uploads(a)) == ['cancelled', 'uploading']

        # Someone who may only approve cannot see or send files.
        page = open_files('bob')
        expect(page.get_by_test_id('user-files-error')).to_contain_text('[403 AUTH-0030]')
        page.get_by_test_id('user-file-input').set_input_files(path)
        expect(page.get_by_test_id('user-upload-problem')).to_contain_text('[403 AUTH-0030]')


def test_dataset_and_stored_commitment_in_browser(studio_business, tmp_path):  # noqa: F811
    """Real file bytes and real app decisions. Lose only the first successful commit response."""
    from playwright.sync_api import expect
    from saintvision.ids import new_id
    from uuid import UUID

    a = studio_business
    path = tmp_path / "weights.bin"
    path.write_bytes(b"synthetic model bytes")
    size, digest = path.stat().st_size, sha256(path.read_bytes()).hexdigest()
    from model_execution_support import seed_execution
    from sqlalchemy import create_engine

    tenant, project, run = a.e.tenant, a.e.project, new_id("run")
    model, unproduced = new_id("model"), new_id("model")
    workspace, workload = new_id("workspace"), new_id("workload")
    # Seed the model and a source run. The versions are registered on the screen.
    user = rows(a, "SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s",
                tenant, a.jwt.subject("requester"))[0][0]
    rows(a, """INSERT INTO public.workspaces(workspace_id,tenant_id,project_id,name,created_by_user_id,created_at)
               VALUES(%s,%s,%s,'work',%s,now())""", workspace, tenant, project, user)
    rows(a, """INSERT INTO public.workloads(workload_id,tenant_id,project_id,objective,spec,spec_sha256,
               contract_version,created_by_user_id,created_at) VALUES(%s,%s,%s,'sample','{}',%s,'v1alpha1',%s,now())""",
         workload, tenant, project, sha256(b"{}").hexdigest(), user)
    rows(a, """INSERT INTO public.runs(run_id,tenant_id,workload_id,workspace_id,requested_by_user_id,created_at)
               VALUES(%s,%s,%s,%s,%s,now())""", run, tenant, workload, workspace, user)
    for each, name in ((model, "sample"), (unproduced, "unproduced")):
        rows(a, """INSERT INTO public.models(model_id,tenant_id,project_id,name,created_at)
                   VALUES(%s,%s,%s,%s,now())""", each, tenant, project, name)

    def panel(page):
        page.get_by_test_id("header-tab-mlops").click()
        page.get_by_test_id("tab-dataset-commitment").click()
        return page.get_by_test_id

    def submit(page, button, suffix, status):
        with page.expect_response(lambda r: r.url.endswith(suffix) and r.request.method == "POST") as sent:
            page.get_by_test_id(button).click()
        assert sent.value.status == status, (suffix, sent.value.status)
        return sent.value.json()

    with explorer(a, tmp_path, max_bytes=1024**2) as open_files:
        page = open_files("requester")
        page.get_by_test_id("user-file-input").set_input_files(path)
        expect(page.get_by_test_id("user-upload")).to_have_attribute("data-phase", "ready", timeout=60000)
        listed = page.get_by_test_id("user-files-list")
        expect(listed).to_contain_text(path.name)
        uri = re.search(r"inv://files/[0-9a-f-]{36}/[0-9a-f-]{36}", listed.inner_text())[0]
        field = panel(page)
        expect(field("btn-commit-stored-model")).to_be_disabled()
        expect(field("btn-measure-stored-model")).to_be_disabled()
        field("input-dataset-name").fill("training")
        dataset = submit(page, "btn-create-dataset", "/datasets", 201)
        expect(field("created-dataset-id")).to_have_text(dataset["datasetId"])
        for name, value in [("tag", "1.0.0"), ("bytes", str(size)), ("records", "1"), ("sha256", digest), ("uri", uri)]:
            field("input-dataset-version-" + name).fill(value)
        registered = submit(page, "btn-register-dataset-version", "/versions", 201)
        assert registered["metadataSource"] == "declared" and registered["storageMetadataMatched"]
        expect(field("created-dataset-version-id")).to_have_text(registered["datasetVersionId"])
        field("input-dataset-version-sha256").fill("0" * 64)
        submit(page, "btn-register-dataset-version", "/versions", 409)
        expect(field("dataset-version-error")).to_be_visible()
        expect(field("dataset-version-result")).to_have_count(0)
        # The uploader can read the project file. No approval is requested or granted here.
        page.get_by_role("button", name="Web Desktop").click()
        page.get_by_test_id("desktop-dock-tile-model-studio").click()
        page.get_by_test_id("workbench-tab-registry").click()
        with page.expect_response(lambda r: r.url.endswith("/storage/files")) as readable:
            page.get_by_test_id("register-sha256-input").fill(digest)
        assert readable.value.status == 200
        size_input = page.get_by_test_id("register-bytesize-input")
        expect(size_input).to_have_value(str(size))
        expect(size_input).not_to_be_editable()
        page.get_by_test_id("register-sha256-input").fill("0" * 64)
        expect(size_input).to_be_editable()
        expect(size_input).to_have_value("")
        expect(page.get_by_test_id("register-model-version-btn")).to_be_disabled()
        size_input.fill("0")
        expect(page.get_by_test_id("register-model-version-btn")).to_be_disabled()
        page.close()

        # 0086 requires a completed source run. Only the lineage is fixture data.
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(a.e.owner))
        try:
            with engine.begin() as connection:
                seed_execution(connection, UUID(str(tenant)), project, run)
        finally:
            engine.dispose()
        page = open_files("alice")
        page.get_by_test_id("header-tab-mlops").click()
        page.get_by_test_id("tab-register").click()
        field = page.get_by_test_id
        # Without a Run the person must accept what this version can never do, before anything is sent.
        field("input-model-id").fill(unproduced)
        with page.expect_response(lambda r: r.url.endswith("/storage/files")) as denied:
            field("input-register-sha256").fill(digest)
        assert denied.value.status == 403
        expect(field("input-register-bytesize")).to_be_editable()
        expect(field("input-register-bytesize")).to_have_value("")
        field("input-register-bytesize").fill(str(size))
        field("input-register-version").fill("0.9.0")
        expect(field("register-run-note")).to_contain_text("저장 모델 확정과 배포를 할 수 없습니다")
        expect(field("register-run-note")).to_contain_text("나중에 실행을 연결할 수도 없습니다")
        expect(field("btn-register-version")).to_be_disabled()
        field("register-without-run").check()
        submit(page, "btn-register-version", "/versions", 201)
        # The only succeeded Run of this project, as the server lists it to this person.
        expect(field("select-register-run").locator("option")).to_have_count(2)
        field("select-register-run").select_option(run)
        field("input-register-version").fill("0.9.1")
        submit(page, "btn-register-version", "/versions", 409)
        expect(field("register-conflict-help")).to_contain_text("같은 파일이 이 모델에 이미 등록되어 있습니다")
        # Another model takes the same file, now with its Run and data version.
        field("input-model-id").fill(model)
        field("input-register-version").fill("1.0.0")
        field("select-register-dataset-version").select_option(registered["datasetVersionId"])
        version = submit(page, "btn-register-version", "/versions", 201)["modelVersionId"]
        expect(field("registry-register-success")).to_contain_text(version)
        assert rows(a, "SELECT model_id,version,produced_by_run_id FROM public.model_versions WHERE tenant_id=%s"
                       " ORDER BY version", tenant) == [(unproduced, "0.9.0", None), (model, "1.0.0", run)]
        assert rows(a, "SELECT kind,subject_id FROM public.model_lineage WHERE tenant_id=%s AND model_version_id=%s"
                       " AND kind='dataset_version'", tenant, version) == [("dataset_version", registered["datasetVersionId"])]

        field = panel(page)
        expect(field("btn-create-dataset")).to_be_disabled()
        field("input-commitment-model-id").fill(unproduced)
        field("input-commitment-license").fill("internal")
        button, suffix = "btn-commit-stored-model", "/storage-commitment"
        field("input-commitment-version").fill("0.9.0")
        field("input-measurement-uri").fill(uri)
        submit(page, "btn-measure-stored-model", "/storage-measurement", 201)
        submit(page, button, suffix, 409)
        expect(field("storage-commitment-error")).to_be_visible()
        field("input-commitment-model-id").fill(model)
        field("input-commitment-version").fill("1.0.0")
        submit(page, button, suffix, 409)
        expect(field("storage-commitment-error")).to_contain_text("측정 기록이 없거나")
        field("input-measurement-uri").fill(uri)
        measured = submit(page, "btn-measure-stored-model", "/storage-measurement", 201)
        mid = str(UUID(measured["measurementId"]))
        expect(field("stored-measurement-id")).to_have_text(mid)
        keys = []

        def lose_once(route):
            keys.append(route.request.headers["idempotency-key"])
            if len(keys) == 1:
                response = route.fetch()
                assert response.status == 201
                route.abort()
            else:
                route.continue_()

        page.route("**/storage-commitment", lose_once)
        field(button).click()
        expect(field("storage-commitment-error")).to_have_attribute("data-error-category", "network_or_lost_response")
        submit(page, button, suffix, 201)
        assert len(keys) == 2 and keys[0] and keys[0] == keys[1]
        expect(field("commitment-measurement-id")).to_have_text(mid)
        expect(field("storage-commitment-truth-warning")).to_contain_text("실행 확인이 아닙니다")
        field("input-commitment-license").fill("changed")
        submit(page, button, suffix, 409)
        expect(field("storage-commitment-result")).to_have_count(0)
        expect(field("storage-commitment-error")).to_contain_text("이미 확정")
        assert rows(a, "SELECT count(*) FROM inv.model_manifests WHERE tenant_id=%s AND model_id=%s", tenant, model) == [(1,)]
        # The browser still has the old project snapshot. The server checks the live grade.
        rows(a, """UPDATE public.project_members SET role_code='viewer'
                   WHERE tenant_id=%s AND project_id=%s AND user_id=(
                       SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s)""",
             tenant, project, tenant, a.jwt.subject("alice"))
        submit(page, button, suffix, 403)
        expect(field("storage-commitment-error")).to_have_attribute("data-error-category", "permission_denied")
        expect(field("storage-commitment-result")).to_have_count(0)
