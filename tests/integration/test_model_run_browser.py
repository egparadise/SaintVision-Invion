"""A local model prepared, approved by two people, started and repeated by hand on the built screen.

The model file is a two-number synthetic sample on a real Linux Node. The operator's part (the offered
folder, its committed manifest and the server's model folder) is done first; from there on the screen
does everything and no response is intercepted. This is no evaluation of an AI model and no physical PC.
"""

import hashlib
import json
import os
import socket
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from business_start_support import business_id, call, linked_project, own, provision_account
from inv.approvals import Principal
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.leases import Allocation
from inv.model_commit import ModelManifestStore
from inv.model_locality import ModelLocalityStore
from inv.model_manifest import ConfiguredModelVerifier, RootBinding
from inv.model_retry import ModelRetryStore
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.observation import NodeObservation
from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
from inv.workspace_files import WorkingGenerations, decode_snapshot
from jwt_support import jwt_fixture
from model_support import model_body
from saintvision.storage.readroot import ReadRoot
# This Node starts once with the Python profile: a folder is only accepted from a first or confirmed channel.
from s12_acceptance_case import node_runtime  # noqa: F401
from test_approval_browser import ROOT, browser_page, pytestmark as browser_marks
from test_approvals import approval  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_start_browser import approve, served, sign_in, watched
from test_studio_browser import synthetic_idp
from browser_routing import stop_routing

pytestmark = [*browser_marks, pytest.mark.skipif(sys.platform != "linux", reason="Linux Node model execution")]
WEIGHTS = b"[2,1]"


@pytest.fixture
def screen(remote, storage, monkeypatch, tmp_path, request):  # noqa: F811
    f = remote
    f.runtime = RestrictedWorkspaceRuntime(
        f.e.db, profile=f.profile, node=f.node, resources={"cpu": f.e.resource, "memory": f.memory},
        signing_key=f.key, policy_version="first-workspace:1", client=f.client)
    working = tmp_path / "working"
    working.mkdir(mode=0o700)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    realm = tmp_path / "model-browser"
    realm.mkdir()
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    who = SimpleNamespace(name="requester")
    identity = SimpleNamespace(token=lambda *_args, **_more: jwt.token(who.name))
    configured = getattr(request, "param", "configured") == "configured"
    folder = tmp_path / "models"
    folder.mkdir(mode=0o700)
    # The server reads its model folders once at start. This offer gets its ID later and then replaces this one.
    models = ModelRetryStore(f.e.db, verifier(f, new_id("stc"), 1, folder)) if configured else None
    with watched(f.runtime), linked_project(
        f.e, jwt, monkeypatch, WorkspaceAPI(f.e.db, WorkingGenerations(working), f.runtime), allowed_origins=[origin],
        object_stores=ObjectStoreRegistry([LocalObjectStore(storage.provider)]), model_retry=models,
    ) as a:
        a.node, a.origin, a.who, a.storage = f, origin, who, storage
        if configured:
            commit_model(a, folder, models)
        a.worker = DeliveryWorker(a.e.db, f.delivery, output_provider=storage.provider)
        with synthetic_idp(identity, origin) as (config, _), served(a.app) as api, \
                browser_page(api, port, entry="/studio", config=config) as page:
            a.page = page
            page.set_default_timeout(20_000)
            try:
                yield a
            finally:
                shot(a, "end")


def verifier(f, contribution, version, folder):
    return ConfiguredModelVerifier([RootBinding(f.e.node, contribution, version, ReadRoot(folder))])


def commit_model(a, folder, models):
    """The owner offers a folder; the operator commits its manifest under a Run that holds the Node."""
    f, base = a.node, "/v1/storage/contributions"
    a.folder = folder
    (folder / "data.bin").write_bytes(WEIGHTS)
    NodeObservation(a.e.db, f.client).poll_resources(f.node)
    own(a, "INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission) VALUES(%s,%s,'resources.manage')",
        (a.e.tenant, a.users["requester"]))
    contribution = call(a, "POST", base, {"nodeId": a.e.node, "declaredPath": str(folder)},
                        status=201).json()["contribution"]["contributionId"]
    call(a, "POST", f"{base}/{contribution}/activation", {}, status=200)
    location = call(a, "POST", a.base + "/storage/locations", {
        "contributionId": contribution, "kind": "dataset", "relativePath": "data.bin", "byteSize": len(WEIGHTS),
        "name": "linear", "version": "1"}, status=201).json()["locationId"]
    own(a, "UPDATE public.data_locations SET checksum_sha256=%s WHERE location_id=%s",
        (hashlib.sha256(WEIGHTS).hexdigest(), location))
    (version,), = own(a, "SELECT version FROM public.storage_contributions WHERE contribution_id=%s", (contribution,))
    checked = verifier(f, contribution, version, folder)
    models.locality = ModelLocalityStore(a.e.db, checked)
    a.model = model_body(a.e.node, [location], [WEIGHTS])
    a.model["format"] = "json-linear-v1"
    a.model["replicas"][0]["locationVersion"] = own(
        a, "SELECT version FROM public.data_locations WHERE location_id=%s", (location,))[0][0]
    principal = Principal(a.e.tenant, a.jwt.subject("requester"))
    with holding(a, 1) as (run, proofs):
        ModelManifestStore(a.e.db, checked).commit(principal, a.project, run, a.model, proofs, key="model-import")


class holding:
    """Another Run that keeps part of the Node's CPU until the block ends."""

    def __init__(self, a, cpu):
        self.a, self.cpu = a, cpu

    def __enter__(self):
        a, e = self.a, self.a.e
        run = e.runs.create(e.tenant, a.project)
        for state in ("validated", "planned"):
            run = e.runs.transition(e.tenant, run["runId"], state, expected_version=run["version"])
        self.leases = e.leases.reserve(e.tenant, a.project, run["runId"], [Allocation(e.resource, self.cpu)],
                                       key="hold-" + run["runId"], ttl_seconds=300)
        proofs = {lease["leaseId"]: lease["fencingToken"] for lease in self.leases}
        for state in ("scheduled", "running"):
            run = e.runs.transition(e.tenant, run["runId"], state, expected_version=run["version"], proofs=proofs)
        return run["runId"], proofs

    def __exit__(self, *_error):
        for lease in self.leases:
            self.a.e.leases.release(self.a.e.tenant, lease["leaseId"], lease["fencingToken"],
                                    authenticated_node_id=self.a.e.node, stop_receipt=str(uuid4()))


def shot(a, name):
    (ROOT / ".work").mkdir(exist_ok=True)
    test = os.environ["PYTEST_CURRENT_TEST"].split("::")[-1].split(" ")[0].replace("[", "-").replace("]", "")
    a.page.screenshot(path=str(ROOT / f".work/model-run-{test}-{name}.png"), full_page=True)


def open_models(a):
    sign_in(a, "requester")
    a.page.get_by_role("button", name="Web Desktop").click()
    a.page.get_by_test_id("desktop-dock-tile-model-studio").click()
    a.page.get_by_test_id("workbench-tab-run-retry").click()
    return a.page.get_by_test_id("model-run-prepare")


def fill(a, *, fail=False):
    page = a.page
    page.get_by_test_id("model-run-sample").click()
    if fail:
        arguments = page.get_by_test_id("model-run-args")
        arguments.fill(arguments.input_value() + "; raise SystemExit(7)")


def prepare(a, status=201):
    with a.page.expect_response(lambda r: r.url.endswith("/model-runs/prepare")) as answer:
        a.page.get_by_test_id("model-run-prepare").click()
    assert answer.value.status == status, answer.value.text()
    return answer.value.json()


def open_run(a, run):
    sign_in(a, "requester")
    a.page.get_by_test_id("header-tab-runs").click()
    a.page.get_by_test_id(f"run-select-btn-{run}").click()


def start(a, status=202):
    with a.page.expect_response(lambda r: r.url.endswith("/model-enqueue")) as answer:
        a.page.get_by_test_id("model-run-start").click()
    assert answer.value.status == status, answer.value.text()


def deliver(a):
    # The open page reads this Run too; a claim that meets such a read is skipped and asked again, as the worker does.
    deadline = time.monotonic() + 8
    outcome = a.worker.once(a.e.tenant)
    while outcome == "idle" and time.monotonic() < deadline:
        time.sleep(0.1)
        outcome = a.worker.once(a.e.tenant)
    assert outcome == "stopped"


def votes(a, run):
    return own(a, """SELECT count(DISTINCT r.approval_id),count(v.actor_id) FROM inv.approval_requests r
        LEFT JOIN inv.approval_votes v USING(tenant_id,approval_id) WHERE r.run_id=%s""", (run,))[0]


def deliveries(a, run):
    return own(a, "SELECT count(*) FROM inv.execution_deliveries WHERE run_id=%s", (run,))[0][0]


def test_two_people_approve_a_model_run_and_again_its_repeat_after_a_failure(screen):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    button = open_models(a)
    expect(button).to_be_enabled()
    page.get_by_test_id("model-run-model-id").fill(a.model["modelId"])
    page.get_by_test_id("model-run-model-version").fill(a.model["version"])
    fill(a, fail=True)
    prepared = prepare(a)
    run = prepared["run"]["runId"]
    assert prepared["generation"] == 1 and prepared["nodeId"] == a.e.node
    expect(page.get_by_test_id("model-run-node-placed")).to_contain_text("서버가 배치한 노드")
    expect(page.get_by_test_id("model-run-votes")).to_contain_text("두 사람 중 0명")
    expect(page.get_by_test_id("model-run-start")).to_be_disabled()
    shot(a, "prepared")

    approve(a, "alice", run)
    open_run(a, run)
    expect(page.get_by_test_id("model-run-votes")).to_contain_text("두 사람 중 1명")
    expect(page.get_by_test_id("model-run-start")).to_be_disabled()
    approve(a, "bob", run)
    open_run(a, run)
    expect(page.get_by_test_id("model-run-start")).to_be_enabled()
    assert votes(a, run) == (1, 2) and deliveries(a, run) == 0
    shot(a, "approved")
    start(a)
    expect(page.get_by_test_id("model-run-state")).to_contain_text("노드는 아직 시작을 알리지 않았습니다")
    assert deliveries(a, run) == 1
    deliver(a)

    # It failed on the Node. Nothing repeats by itself; the detail offers the repeat to the person.
    expect(page.get_by_test_id("model-run-sample")).to_be_visible(timeout=30_000)
    assert own(a, "SELECT state FROM inv.runs WHERE run_id=%s", (run,)) == [("failed",)]
    assert own(a, "SELECT count(*) FROM inv.model_retry_lineage WHERE parent_run_id=%s", (run,)) == [(0,)]
    expect(page.get_by_test_id("model-run-panel")).to_contain_text("두 사람의 승인을 새로 받습니다")
    shot(a, "failed")
    fill(a)
    # The server takes the repeat, but its answer is lost on the way. After a new page load the same input asks
    # for that answer again, and the failed run keeps exactly one repeat.
    lost = []

    def lose(route):
        answer = route.fetch()
        lost.append((answer.status, answer.json()["run"]["runId"], route.request.headers["idempotency-key"]))
        route.abort()

    page.route("**/model-runs/prepare", lose)
    page.get_by_test_id("model-run-prepare").click()
    expect(page.get_by_test_id("model-run-refusal")).to_have_attribute("data-kind", "unknown")
    stop_routing(page, "**/model-runs/prepare")
    open_run(a, run)
    expect(page.get_by_test_id("model-run-recheck-note")).to_be_visible()
    shot(a, "repeat-answer-lost")
    fill(a)
    with page.expect_request(lambda r: r.url.endswith("/model-runs/prepare")) as again:
        repeated = prepare(a)
    assert lost == [(201, repeated["run"]["runId"], again.value.headers["idempotency-key"])]
    child = repeated["run"]["runId"]
    assert repeated["generation"] == 2 and child != run
    assert own(a, "SELECT child_run_id FROM inv.model_retry_lineage WHERE parent_run_id=%s", (run,)) == [(child,)]
    expect(page.get_by_test_id("model-run-votes")).to_contain_text("두 사람 중 0명")
    expect(page.get_by_test_id("model-run-start")).to_be_disabled()
    assert votes(a, child) == (1, 0) and deliveries(a, child) == 0
    shot(a, "repeat-prepared")
    approve(a, "alice", child)
    approve(a, "bob", child)
    open_run(a, child)
    start(a)
    assert votes(a, child) == (1, 2)
    deliver(a)
    # By the state badge: the drawing of the steps has the word "succeeded" on it from the start.
    expect(page.get_by_test_id("run-detail-status-badge")).to_have_text("SUCCEEDED", timeout=30_000)
    # Nothing is left to do for a model run that succeeded, so its box goes away.
    expect(page.get_by_test_id("model-run-progress")).to_have_count(0)
    (workload,), = own(a, "SELECT workload FROM inv.model_runtime_inputs WHERE run_id=%s", (child,))
    raw = a.storage.restore(a.e.tenant, a.project, child, 1, workload["modelInput"]["inputId"])
    _, files = decode_snapshot(raw, a.workspace)
    assert json.loads(files["outputs/prediction.json"]) == {"prediction": 7}
    assert files["model/0000.bin"] == WEIGHTS


def test_each_refusal_of_the_real_server_is_told_apart(screen):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    open_models(a)
    page.get_by_test_id("model-run-model-id").fill(a.model["modelId"])
    page.get_by_test_id("model-run-model-version").fill(a.model["version"])
    fill(a)
    refusal = page.get_by_test_id("model-run-refusal")
    with holding(a, 900):
        with page.expect_response(lambda r: r.url.endswith("/model-runs/prepare")) as full:
            page.get_by_test_id("model-run-prepare").click()
        assert full.value.status in (409, 503), full.value.text()
        expect(refusal).to_have_attribute("data-kind", "no-slot")
        expect(refusal).to_contain_text("지금은 실행할 자리가 없습니다")
        shot(a, "no-slot")
    # The same request goes through once there is room: the refusal left nothing behind.
    run = prepare(a)["run"]["runId"]
    expect(refusal).to_have_count(0)
    approve(a, "alice", run)
    approve(a, "bob", run)
    open_run(a, run)
    expect(page.get_by_test_id("model-run-start")).to_be_enabled()
    (a.folder / "data.bin").write_bytes(b"[9,9]")
    start(a, status=409)
    expect(refusal).to_have_attribute("data-kind", "conflict")
    expect(refusal).to_contain_text("모델 파일을 확인하지 못했습니다")
    shot(a, "changed-file")
    (a.folder / "data.bin").write_bytes(WEIGHTS)
    own(a, "UPDATE inv.project_grants SET can_request=false WHERE project_id=%s AND subject_id=%s",
        (a.project, a.jwt.subject("requester")))
    start(a, status=403)
    expect(refusal).to_have_attribute("data-kind", "forbidden")
    shot(a, "forbidden")
    assert deliveries(a, run) == 0


@pytest.mark.parametrize("screen", ["not_configured"], indirect=True)
def test_a_server_without_a_model_folder_offers_no_button(screen):
    from playwright.sync_api import expect
    button = open_models(screen)
    expect(screen.page.get_by_test_id("model-run-unavailable")).to_contain_text("모델 실행이 설정되어 있지 않습니다")
    expect(button).to_be_disabled()
    expect(screen.page.get_by_test_id("model-run-args")).to_have_count(0)


def test_a_person_who_may_only_view_is_told_about_permission_and_not_the_connection(screen):
    from playwright.sync_api import expect
    a, page = screen, screen.page
    # The operator links the account; the product API makes the person a viewer of the project.
    viewer = business_id("user")
    with psycopg.connect(a.e.owner, autocommit=True) as conn:
        assert provision_account.apply(
            conn, reason="synthetic viewer test", tenant=str(a.e.tenant), project=None,
            user=viewer, subject=a.jwt.subject("viewer"), grant="account-only")["linked"]
    call(a, "PUT", f"{a.base}/members/{viewer}", {"roleCode": "viewer"}, status=200)
    sign_in(a, "viewer")
    for tab, path, title, sentence in (
        ("runs", "/runs", "Run 작업 목록을 볼 권한 없음", "이 계정에는 Run 작업 목록을 볼 권한이 없습니다"),
        ("approvals", "/approvals", "승인 안건을 볼 권한 없음", "이 계정에는 승인 요청 목록을 볼 권한이 없습니다"),
    ):
        with page.expect_response(lambda r: r.url.split("?")[0].endswith(a.base + path)) as answer:  # noqa: B023
            page.get_by_test_id(f"header-tab-{tab}").click()
        assert answer.value.status == 403 and answer.value.json()["code"] == "AUTH-0030", answer.value.text()
        expect(page.get_by_text(title, exact=True)).to_be_visible()
        expect(page.get_by_text(sentence)).to_contain_text("AUTH-0030")
        expect(page.get_by_text("통신할 수 없")).to_have_count(0)
        shot(a, tab)
    # A request that gets no answer at all is still a connection problem.
    # Opening the tab asks nothing: the list is read every five seconds or when the person presses the button.
    runs, blocked = a.base + "/runs", []

    def block(route):
        blocked.append(route.request.url)
        route.abort()

    page.route("**" + runs + "*", block)
    page.get_by_test_id("header-tab-runs").click()
    with page.expect_event("requestfailed", lambda r: r.url.split("?")[0].endswith(runs)):
        page.get_by_role("button", name="다시 시도", exact=True).click()
    assert blocked
    expect(page.get_by_text("서버와 통신할 수 없어 Run 작업 목록을 조회하지 못했습니다")).to_be_visible()
    expect(page.get_by_text("Run 작업 목록을 볼 권한 없음", exact=True)).to_have_count(0)
    shot(a, "no-answer")
