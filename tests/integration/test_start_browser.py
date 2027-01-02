"""The screen's start button, two people's approval in the browser, a real Node and its result.

Nothing is intercepted except where a test loses one response on purpose. The project comes
from the product API and the operator's two commands; no business row is written here.
"""

from contextlib import contextmanager
import re
import socket
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import uvicorn

from business_start_support import linked_project, own, readiness
from inv.dispatch import DeliveryWorker
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.workspace_api import WorkspaceAPI
from inv.workspace_files import decode_snapshot
from test_approval_browser import ROOT, browser_page, pytestmark as browser_marks
from test_approvals import approval  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_node_runtime import node_runtime  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_studio_browser import synthetic_idp
from test_workspace_start import first  # noqa: F401
from browser_routing import stop_routing

pytestmark = [*browser_marks, pytest.mark.skipif(sys.platform != "linux", reason="Linux first Workspace execution")]
PROGRAM = ("from pathlib import Path\nPath('outputs').mkdir(exist_ok=True)\n"
           "Path('outputs/result.txt').write_text('started from the screen')\n")
OBJECTIVE = "화면에서 시작한 첫 작업"
GIB = 1024 ** 3


@contextmanager
def served(app):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        assert server.started
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@contextmanager
def watched(runtime):
    """The operator's observation loop: the server only trusts a Node seen within a minute."""
    stop, ended = Event(), []

    def loop():
        while not stop.wait(15):
            try:
                runtime.observe()
            except Exception as error:
                # It has already asked again as often as the product does. Keep the kind, not the text.
                ended.append((type(error).__name__, getattr(error, "code", None), getattr(error, "status", None)))
                return

    runtime.observe()
    thread = Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield
    except BaseException as error:
        if ended:
            error.add_note(f"The Node was no longer observed after {ended}")
        raise
    finally:
        stop.set()
        thread.join(timeout=20)
    assert not ended, f"The Node was no longer observed after {ended}"


def enable_terminal(f):
    import base64
    import json
    import subprocess
    from dataclasses import replace
    import psycopg
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from inv.node_channels import provision_channel
    from inv.node_transport import NodeDelivery
    from inv.sessions import RenewalAuthority
    from test_node_delivery import start

    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    key = Ed25519PrivateKey.generate()
    f.profile = f.runtime.profile = replace(f.profile, allow_terminal=True, renewable=True, max_timeout_seconds=90)
    limits = f.path / "limits.json"
    limits.write_text(json.dumps(dict(
        protocols=[1, 2], maxConcurrent=1, totalCpuMillis=1000,
        maxCpuMillisPerExecution=500, totalMemoryBytes=1024**3,
        maxMemoryBytesPerExecution=128*1024**2, maxWallSeconds=600,
        maxLeaseWindowSeconds=50, renewalPublicKeys=[dict(
            state="active", publicKey=base64.b64encode(key.public_key().public_bytes_raw()).decode())])))
    subprocess.run(["sudo", "chown", "root:root", str(limits)], check=True)
    f.args.extend(["--limits", str(limits)])
    start(f)
    with psycopg.connect(f.e.owner) as conn:
        provision_channel(conn, f.node, epoch=f.e.epoch, endpoint=f.endpoint,
                          certificate_der=f.server_cert.der, expected_version=2)
    f.runtime.observe()
    with psycopg.connect(f.e.owner) as conn:
        conn.execute("INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)"
                     " VALUES(%s,%s,2,1,'operator')", (f.e.tenant, f.e.node))
    authority = RenewalAuthority((key,), frozenset({f.runtime.policy_version}), frozenset({f.profile.version}))
    f.delivery = NodeDelivery(f.e.db, f.client, authority=authority)
    return authority


@pytest.fixture
def screen(first, monkeypatch, tmp_path, request):  # noqa: F811
    f = first
    authority = enable_terminal(f) if getattr(request, "param", None) == "terminal" else None
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    from jwt_support import jwt_fixture
    realm = tmp_path / "start-browser"
    realm.mkdir()
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    who = SimpleNamespace(name="requester")
    identity = SimpleNamespace(token=lambda *_args, **_more: jwt.token(who.name))
    with watched(f.runtime), linked_project(
        f.e, jwt, monkeypatch, WorkspaceAPI(f.e.db, f.working, f.runtime), allowed_origins=[origin],
        object_stores=ObjectStoreRegistry([LocalObjectStore(f.storage.provider)]),
    ) as a, synthetic_idp(identity, origin) as (config, _), served(a.app) as api, \
            browser_page(api, port, entry="/studio", config=config) as page:
        a.node, a.page, a.origin, a.who = f, page, origin, who
        a.authority = authority
        page.set_default_timeout(20_000)
        try:
            yield a
        finally:
            (ROOT / ".work").mkdir(exist_ok=True)
            page.screenshot(path=str(ROOT / ".work/start-browser.png"), full_page=True)


def sign_in(a, name):
    """A new page load: nothing the earlier person typed or was given is left in memory."""
    a.who.name = name
    a.page.goto(a.origin + "/studio")
    with a.page.expect_response(lambda r: r.url.endswith("/v1/session")) as session:
        a.page.get_by_role("button", name="조직 계정으로 로그인").click()
    assert session.value.status == 200
    a.page.wait_for_load_state("networkidle")


def step(a, number):
    a.page.get_by_test_id(f"studio-stepper-step-{number}").click()


def open_studio(a):
    a.page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
    choose_workspace(a)


def choose_workspace(a):
    with a.page.expect_response(lambda r: "/start-readiness" in r.url) as shown:
        a.page.get_by_role("button", name="워크스페이스 work 선택").click()
    assert shown.value.status == 200 and shown.value.json()["canPrepare"] is True, shown.value.text()


def fill(a):
    open_studio(a)
    describe_work(a)


def describe_work(a):
    step(a, 2)
    a.page.get_by_test_id("studio-cpu-size").select_option("0.5")
    a.page.get_by_test_id("studio-memory-size").select_option("0.125")
    step(a, 3)
    a.page.get_by_test_id("studio-new-file-path").fill("scripts/pipeline.py")
    a.page.get_by_test_id("studio-new-file").click()
    a.page.locator("textarea").first.fill(PROGRAM)
    a.page.get_by_test_id("studio-run-objective-input").fill(OBJECTIVE)


def refreshed(a, times=2):
    """The app reads the Run list again by itself every few seconds."""
    for _ in range(times):
        with a.page.expect_response(lambda r: r.request.method == "GET" and r.url.split("?")[0].endswith("/runs")) as listed:
            pass
        assert listed.value.status == 200
    a.page.wait_for_timeout(500)


def refreshes_leave_the_choice(a, run):
    """A Run opened from its page is shown once; later refreshes move neither the step nor the Run."""
    from playwright.sync_api import expect
    page = a.page
    page.get_by_test_id("header-tab-runs").click()
    page.get_by_test_id(f"run-select-btn-{run}").click()
    page.get_by_role("button", name="Developer Studio에서 열기").click()
    expect(page.get_by_test_id("studio-stepper-step-4")).to_have_attribute("aria-selected", "true")
    step(a, 1)
    refreshed(a)
    expect(page.get_by_test_id("studio-stepper-step-1")).to_have_attribute("aria-selected", "true")
    choose_workspace(a)
    describe_work(a)
    refreshed(a)
    expect(page.get_by_test_id("studio-stepper-step-3")).to_have_attribute("aria-selected", "true")
    expect(page.get_by_test_id("studio-run-objective-input")).to_have_value(OBJECTIVE)
    press(a)
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("pending")
    (new,), = own(a, "SELECT run_id FROM inv.runs WHERE project_id=%s AND run_id<>%s", (a.project, run))
    step(a, 3)
    refreshed(a)
    expect(page.get_by_test_id("studio-stepper-step-3")).to_have_attribute("aria-selected", "true")
    step(a, 4)
    expect(page.get_by_text(f"실행 세션: {new}")).to_be_visible()
    assert rows(a) == (2, 2, 2)


def press(a):
    a.page.get_by_test_id("studio-run-prepare-button").click()


def rows(a):
    return own(a, """SELECT (SELECT count(*) FROM inv.runs WHERE project_id=%(p)s),
        (SELECT count(*) FROM inv.business_runs WHERE project_id=%(p)s),
        (SELECT count(*) FROM inv.approval_requests r JOIN inv.runs u USING(tenant_id,run_id) WHERE u.project_id=%(p)s)""",
               {"p": a.project})[0]


def approve(a, name, run=None):
    """Approve what is shown first, or pick the request of `run` from the list as a person has to when there are two."""
    from playwright.sync_api import expect
    sign_in(a, name)
    a.page.get_by_role("button", name="승인 센터", exact=True).click()
    if run:
        (wanted,), = own(a, "SELECT approval_id FROM inv.approval_requests WHERE run_id=%s", (run,))
        a.page.get_by_test_id(f"approval-item-{wanted}").click()
    button = a.page.get_by_role("button", name="승인 확정")
    expect(button).to_be_enabled()
    with a.page.expect_response(lambda r: r.url.endswith("/decision")) as decision:
        button.click()
    assert decision.value.status == 200, decision.value.text()


def refused_starts(a, run):
    """The server really answers 503, 409 and 403; each is explained beside the button and starts nothing."""
    from playwright.sync_api import expect
    from inv.errors import DomainError
    from inv.workspace_start import WorkspaceStart

    button, problem = a.page.get_by_test_id("studio-start-enqueue-button"), a.page.get_by_test_id("studio-start-error")
    keys = []
    for error, advice in (
        (DomainError("NODE-0050", "Node observation capacity reached", 503, retryable=True), "잠시 뒤"),
        (DomainError("GRAPH-0003", "Run version differs", 409), "승인 상태 다시 확인"),
        (DomainError("AUTH-0030", "Current project grant required", 403), "권한이 없습니다"),
    ):
        with patch.object(WorkspaceStart, "enqueue", side_effect=error), \
                a.page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as refused:
            button.click()
        assert refused.value.status == error.status, refused.value.text()
        keys.append(refused.value.request.headers["idempotency-key"])
        expect(problem).to_have_attribute("role", "alert")
        expect(problem).to_contain_text(advice)
        expect(problem).to_contain_text(f"[{error.status} {error.code}]")
        expect(button).to_be_enabled()
    assert len(set(keys)) == 1 and rows(a) == (1, 1, 1)
    assert own(a, "SELECT count(*) FROM inv.execution_deliveries WHERE run_id=%s", (run,)) == [(0,)]


def start_approved(screen):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    sign_in(a, "requester")
    fill(a)
    terminal = page.get_by_test_id("studio-start-terminal")
    if a.authority:
        terminal.check()
        page.locator("textarea").first.fill("import time\nprint('terminal-ready', flush=True)\ntime.sleep(22)\n" + PROGRAM + "print('terminal-final', end='')\n")
    else:
        expect(terminal).to_be_disabled()
        expect(page.get_by_test_id("studio-terminal-reason")).to_be_visible()
    press(a)
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("pending")
    assert rows(a) == (1, 1, 1)
    assert own(a, "SELECT w.objective FROM public.workloads w WHERE w.project_id=%s", (a.project,)) == [(OBJECTIVE,)]
    run, = own(a, "SELECT run_id FROM inv.runs WHERE project_id=%s", (a.project,))[0]
    expect(page.get_by_test_id("studio-start-enqueue-button")).to_have_count(0)
    approve(a, "alice")
    # One approval starts nothing, whoever looks.
    sign_in(a, "requester")
    open_studio(a)
    step(a, 4)
    page.get_by_test_id("studio-start-approval-refresh").click()
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("pending")
    expect(page.get_by_test_id("studio-start-enqueue-button")).to_have_count(0)
    approve(a, "bob")
    sign_in(a, "requester")
    open_studio(a)
    step(a, 4)
    page.get_by_test_id("studio-start-approval-refresh").click()
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved")
    assert own(a, "SELECT count(*) FROM inv.execution_deliveries WHERE run_id=%s", (run,)) == [(0,)]
    refused_starts(a, run)
    with page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as accepted:
        page.get_by_test_id("studio-start-enqueue-button").click()
    assert accepted.value.status == 202, accepted.value.text()
    expect(page.get_by_test_id("studio-start-error")).to_have_count(0)
    assert own(a, "SELECT count(*) FROM inv.execution_deliveries WHERE run_id=%s", (run,)) == [(1,)]
    return run, accepted.value.json()["commandId"]


def test_the_button_two_approvals_a_real_node_and_the_result(screen):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    run, _ = start_approved(a)
    worker = DeliveryWorker(a.e.db, a.node.delivery, output_provider=a.node.storage.provider)
    # The open page reads this Run too; a claim that meets such a read is skipped and asked again, as the worker does.
    deadline = time.monotonic() + 8
    outcome = worker.once(a.e.tenant)
    while outcome == "idle" and time.monotonic() < deadline:
        time.sleep(0.1)
        outcome = worker.once(a.e.tenant)
    assert outcome == "stopped"
    expect(page.get_by_test_id("studio-execution-status-badge")).to_contain_text("SUCCEEDED")
    expect(page.get_by_text("✓ 산출물 검증 완료 (Output Verified)")).to_be_visible()
    assert rows(a) == (1, 1, 1)
    raw = a.node.storage.restore(a.e.tenant, a.project, run, 1, "first")
    _, files = decode_snapshot(raw, a.workspace)
    assert files["outputs/result.txt"] == b"started from the screen"
    assert files["scripts/pipeline.py"].decode() == PROGRAM
    assert set(files) == {"scripts/pipeline.py", "outputs/result.txt"}
    # A finished Run cannot be resumed, and the screen says so instead of offering it.
    step(a, 3)
    expect(page.get_by_test_id("studio-resume-prepare")).to_be_disabled()
    expect(page.get_by_test_id("studio-resume-unsupported")).to_contain_text("복구 대기 중(recovering)인 실행만")
    refreshes_leave_the_choice(a, run)


def test_the_screen_offers_only_sizes_the_server_allows(screen):
    a, profile = screen, readiness(screen)["profile"]
    sign_in(a, "requester")
    open_studio(a)
    step(a, 2)
    for name, unit, limit in (("cpu", 1000, profile["maxCpuMillis"]), ("memory", GIB, profile["maxMemoryBytes"])):
        select = a.page.get_by_test_id(f"studio-{name}-size")
        offered = [float(value) * unit for value in
                   select.locator("option").evaluate_all("all => all.map(o => o.value)")]
        assert offered and max(offered) == limit and min(offered) > 0
        assert float(select.input_value()) * unit <= limit


@pytest.mark.parametrize("reload", [False, True], ids=["same_page", "after_a_reload"])
@pytest.mark.parametrize("lost", ["runs", "start/prepare"])
def test_a_lost_response_does_not_make_a_second_run(screen, lost, reload):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    sign_in(a, "requester")
    fill(a)
    seen = []

    def lose(route):
        if route.request.method != "POST":
            return route.fallback()
        seen.append(route.fetch().status)
        route.abort()

    pattern = "**/v1/projects/*/runs" + ("" if lost == "runs" else "/*/" + lost)
    page.route(pattern, lose)
    press(a)
    expect(page.get_by_test_id("studio-run-prepare-button")).to_be_enabled()
    stop_routing(page, pattern)
    assert seen == [201]
    assert own(a, "SELECT count(*) FROM inv.runs WHERE project_id=%s", (a.project,)) == [(1,)]
    if reload:
        sign_in(a, "requester")
        fill(a)
    press(a)
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("pending")
    assert rows(a) == (1, 1, 1)


def keep_every_close_text(page):
    """Every wording the closed terminal showed, also one that was replaced seconds later."""
    page.evaluate("""() => {
      window.closeTexts = [];
      new MutationObserver(() => {
        const text = document.querySelector('[data-testid="terminal-close-diagnostic"]')?.textContent;
        if (text && window.closeTexts.at(-1) !== text) window.closeTexts.push(text);
      }).observe(document.body, { subtree: true, childList: true, characterData: true });
    }""")


def hold_results_until_the_terminal_closed(page):
    """The real answers reach the page only after the close, as with the five seconds between two reads."""
    page.evaluate("""() => {
      const real = window.fetch;
      window.fetch = async (...args) => {
        const answer = await real(...args);
        const url = String(args[0]?.url ?? args[0]);
        while (url.endsWith('/result') && !window.closeTexts.length) await new Promise((go) => setTimeout(go, 50));
        return answer;
      };
    }""")


@pytest.mark.parametrize("screen", ["terminal"], indirect=True, ids=["renewable"])
def test_terminal_connects_to_the_approved_command(screen, record_property):
    from concurrent.futures import ThreadPoolExecutor
    from inv.long_runs import RenewalWorker
    from playwright.sync_api import expect

    a, f = screen, screen.node
    run, command = start_approved(a)
    keep_every_close_text(a.page)

    def serve():
        worker = DeliveryWorker(a.e.db, f.delivery, output_provider=f.storage.provider)
        renewer = RenewalWorker(a.e.db, f.client, f.delivery.channels, screen.authority)
        try:
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                if worker.once(a.e.tenant, command_id=command) == "stopped":
                    return
                for pending in renewer.sweep(a.e.tenant):
                    pending.result(timeout=5)
                time.sleep(.25)
            pytest.fail("Terminal execution did not stop")
        finally:
            renewer.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(serve)
        expect(a.page.get_by_test_id("web-terminal-container")).to_contain_text("terminal-ready", timeout=20000)
        hold_results_until_the_terminal_closed(a.page)
        assert own(a, """SELECT count(*) FROM inv.terminal_tickets
                         WHERE command_id=%s AND run_id=%s AND consumed_at IS NOT NULL""", (command, run)) == [(1,)]
        result.result(timeout=50)
    # The program prints its last line and exits at once: the line stays and the end is not called a refusal.
    closed = a.page.get_by_test_id("terminal-close-diagnostic")
    expect(closed).to_contain_text("프로그램이 끝났습니다", timeout=20000)
    expect(closed).to_contain_text("종료 코드 0 ", timeout=20000)
    # Nor is it called ended before the browser has read how the server ended it.
    texts = a.page.evaluate("window.closeTexts")
    record_property("closeTexts", " || ".join(texts))
    assert "터미널 연결이 닫혔습니다" in texts[0] and "서버에서 확인하는 중입니다" in texts[0], texts
    told = [text for text in texts if "프로그램이 끝났습니다" in text]
    assert told and all(re.search(r"종료 코드 (\d+ |미확인)", text) for text in told), told
    expect(a.page.get_by_test_id("terminal-raw-stream")).to_contain_text("terminal-final")
    expect(a.page.get_by_test_id("terminal-error-alert")).to_have_count(0)
    expect(a.page.get_by_test_id("studio-execution-status-badge")).to_contain_text("SUCCEEDED")
