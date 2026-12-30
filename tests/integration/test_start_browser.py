"""The screen's start button, two people's approval in the browser, a real Node and its result.

Nothing is intercepted except where a test loses one response on purpose. The project comes
from the product API and the operator's two commands; no business row is written here.
"""

from contextlib import contextmanager
import socket
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace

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
    stop = Event()

    def loop():
        while not stop.wait(15):
            runtime.observe()

    runtime.observe()
    thread = Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=20)


@pytest.fixture
def screen(first, monkeypatch, tmp_path):  # noqa: F811
    f = first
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
    with a.page.expect_response(lambda r: "/start-readiness" in r.url) as shown:
        a.page.get_by_role("button", name="워크스페이스 work 선택").click()
    assert shown.value.status == 200 and shown.value.json()["canPrepare"] is True, shown.value.text()


def fill(a):
    open_studio(a)
    step(a, 2)
    a.page.get_by_test_id("studio-cpu-size").select_option("0.5")
    a.page.get_by_test_id("studio-memory-size").select_option("0.125")
    step(a, 3)
    a.page.get_by_role("button", name="📄 pipeline.py").click()
    a.page.locator("textarea").first.fill(PROGRAM)
    a.page.get_by_test_id("studio-run-objective-input").fill(OBJECTIVE)


def press(a):
    a.page.get_by_test_id("studio-run-prepare-button").click()


def rows(a):
    return own(a, """SELECT (SELECT count(*) FROM inv.runs WHERE project_id=%(p)s),
        (SELECT count(*) FROM inv.business_runs WHERE project_id=%(p)s),
        (SELECT count(*) FROM inv.approval_requests r JOIN inv.runs u USING(tenant_id,run_id) WHERE u.project_id=%(p)s)""",
               {"p": a.project})[0]


def approve(a, name):
    from playwright.sync_api import expect
    sign_in(a, name)
    a.page.get_by_role("button", name="승인 센터", exact=True).click()
    button = a.page.get_by_role("button", name="승인 확정")
    expect(button).to_be_enabled()
    with a.page.expect_response(lambda r: r.url.endswith("/decision")) as decision:
        button.click()
    assert decision.value.status == 200, decision.value.text()


def test_the_button_two_approvals_a_real_node_and_the_result(screen):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    sign_in(a, "requester")
    fill(a)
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
    with page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as accepted:
        page.get_by_test_id("studio-start-enqueue-button").click()
    assert accepted.value.status == 202, accepted.value.text()
    worker = DeliveryWorker(a.e.db, a.node.delivery, output_provider=a.node.storage.provider)
    assert worker.once(a.e.tenant) == "stopped"
    expect(page.get_by_test_id("studio-execution-status-badge")).to_contain_text("SUCCEEDED")
    expect(page.get_by_text("✓ 산출물 검증 완료 (Output Verified)")).to_be_visible()
    assert rows(a) == (1, 1, 1)
    raw = a.node.storage.restore(a.e.tenant, a.project, run, 1, "first")
    _, files = decode_snapshot(raw, a.workspace)
    assert files["outputs/result.txt"] == b"started from the screen"
    assert files["scripts/pipeline.py"].decode() == PROGRAM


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
    page.unroute(pattern)
    assert seen == [201]
    assert own(a, "SELECT count(*) FROM inv.runs WHERE project_id=%s", (a.project,)) == [(1,)]
    if reload:
        sign_in(a, "requester")
        fill(a)
    press(a)
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("pending")
    assert rows(a) == (1, 1, 1)
