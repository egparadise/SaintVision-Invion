"""The sample check button of a contributed folder, pressed on the built screen.

The folder is registered, catalogued and given its expectation the way its owner and the operator
do it; the Node reads the real files and signs what it saw. Nothing is intercepted except where one
test loses one response on purpose.
"""

from dataclasses import asdict
import hashlib
import json
import os
import select
import socket
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from business_start_support import call, linked_project, own
from inv.node_channels import NodeChannels
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.observation import NodeObservation
from inv.storage_check_collect import StorageCheckCollector
from inv.storage_sampling import canonical
from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
from inv.workspace_files import WorkingGenerations
from jwt_support import jwt_fixture
# This Node starts once with the Python profile: a folder is only accepted from a first or confirmed channel.
from s12_acceptance_case import Catalogue, node_runtime  # noqa: F401
from test_approval_browser import ROOT, browser_page, pytestmark as browser_marks
from test_approvals import approval  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_start_browser import served, sign_in
from test_studio_browser import synthetic_idp
from browser_routing import stop_routing

pytestmark = [*browser_marks, pytest.mark.skipif(sys.platform != "linux", reason="Linux Node")]
MIB = 1024 ** 2
ORIGINAL = b"synthetic contributed bytes\n" * 64


@pytest.fixture
def screen(remote, storage, monkeypatch, tmp_path, request):  # noqa: F811
    f = remote
    f.runtime = RestrictedWorkspaceRuntime(
        f.e.db, profile=f.profile, node=f.node, resources={"cpu": f.e.resource, "memory": f.memory},
        signing_key=f.key, policy_version="first-workspace:1", client=f.client)
    working = tmp_path / "working"
    working.mkdir(mode=0o700)
    mode = getattr(request, "param", "configured")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    realm = tmp_path / "sample-browser"
    realm.mkdir()
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    who = SimpleNamespace(name="requester")
    identity = SimpleNamespace(token=lambda *_args, **_more: jwt.token(who.name))
    collector = None if mode == "server_not_set" else StorageCheckCollector(f.e.db, f.client, Catalogue())
    f.runtime.observe()
    with linked_project(
        f.e, jwt, monkeypatch, WorkspaceAPI(f.e.db, WorkingGenerations(working), f.runtime), allowed_origins=[origin],
        object_stores=ObjectStoreRegistry([LocalObjectStore(storage.provider)]), storage_sample_collector=collector,
    ) as a:
        a.node, a.origin, a.who = f, origin, who
        contribute(a, tmp_path / "contributed", policy=mode != "node_not_set")
        with synthetic_idp(identity, origin) as (config, _), served(a.app) as api, \
                browser_page(api, port, entry="/studio", config=config) as page:
            a.page = page
            page.set_default_timeout(20_000)
            a.sent = []
            page.on("request", lambda r: a.sent.append(r.headers.get("idempotency-key"))
                    if r.method == "POST" and r.url.endswith("/storage-samples") else None)
            try:
                yield a
            finally:
                shot(a, "end")


def shot(a, name):
    (ROOT / ".work").mkdir(exist_ok=True)
    test = os.environ["PYTEST_CURRENT_TEST"].split("::")[-1].split(" ")[0].replace("[", "-").replace("]", "")
    a.page.screenshot(path=str(ROOT / f".work/storage-sample-{test}-{name}.png"), full_page=True)


def catalogue(a, name, content):
    a.node.runtime.observe()
    (a.folder / name).write_bytes(content)
    return call(a, "POST", a.base + "/storage/locations", {
        "contributionId": a.contribution, "kind": "dataset", "relativePath": name, "byteSize": len(content),
        "name": name, "version": "1"}, status=201).json()["locationId"]


def contribute(a, folder, *, policy):
    """The owner offers and catalogues a folder; the operator sets its Node and its expectation."""
    f, base = a.node, "/v1/storage/contributions"
    a.folder = folder
    folder.mkdir()
    NodeObservation(a.e.db, f.client).poll_resources(f.node)
    own(a, "INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission) VALUES(%s,%s,'resources.manage')",
        (a.e.tenant, a.users["requester"]))
    a.contribution = call(a, "POST", base, {"nodeId": a.e.node, "declaredPath": str(folder)},
                          status=201).json()["contribution"]["contributionId"]
    call(a, "POST", f"{base}/{a.contribution}/activation", {}, status=200)
    location = catalogue(a, "data.bin", ORIGINAL)
    # The check is recorded under a Run that has not ended.
    a.run = call(a, "POST", a.base + "/runs", {}, status=201).json()["runId"]
    if not policy:
        return
    version = own(a, "SELECT version FROM public.storage_contributions WHERE contribution_id=%s", (a.contribution,))[0][0]
    path = f.path / "storage-policy.json"
    path.write_bytes(canonical(dict(
        channel=asdict(NodeChannels(a.e.db).snapshot(f.node, observation_only=True)),
        contribution_id=a.contribution, root_version=version, root=str(folder))))
    path.chmod(0o600)
    args = list(f.daemon.args)
    args[args.index("--listen") + 1] = urlsplit(f.endpoint).netloc
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    f.daemon = subprocess.Popen([*args, "--storage-policy", str(path)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    assert select.select([f.daemon.stdout], [], [], 10)[0] and f.daemon.stdout.readline(), "the Node did not restart"
    f.runtime.observe()
    values = dict(tenant=a.e.tenant, project=a.project, run=a.run, node=a.e.node, root=folder,
                  contribution=a.contribution, location=location, path="data.bin", size=len(ORIGINAL), version=1,
                  sha256=hashlib.sha256(ORIGINAL).hexdigest(), reason="synthetic first sample")
    values["root-version"] = version

    def expectation(*step):
        command = [sys.executable, "tools/provision_storage_baseline.py"]
        for name, value in values.items():
            command.extend(["--" + name, str(value)])
        done = subprocess.run([*command, *map(str, step)], capture_output=True, timeout=35, cwd=ROOT,
                              env=dict(os.environ, INV_PROVISION_DSN=a.e.owner))
        assert done.returncode == 0, done.stdout
        return json.loads(done.stdout)

    registered = expectation("--register")["registration"]
    tls = f.client_files
    assert expectation("--verify", registered, "--ca", tls["ca_file"], "--cert", tls["certificate_file"],
                       "--key", tls["key_file"])["ready"] is True


def open_storage(a, name="requester"):
    sign_in(a, name)
    a.page.get_by_test_id("header-tab-fabric").click()
    a.page.get_by_role("tab", name="스토리지 기여 원장").click()
    return a.page.get_by_test_id("storage-sample-request-btn"), a.page.get_by_test_id("storage-sample-state")


def is_state(state, name, words):
    from playwright.sync_api import expect
    expect(state).to_have_attribute("data-state", name)
    expect(state).to_contain_text(words)


def checks(a):
    return own(a, """SELECT healthy,sampled_count,mismatch_count FROM public.storage_checks
        WHERE tenant_id=%s AND contribution_id=%s ORDER BY checked_at""", (a.e.tenant, a.contribution))


def test_the_button_shows_a_match_and_then_a_changed_file(screen):
    from playwright.sync_api import expect
    a = screen
    button, state = open_storage(a)
    expect(a.page.get_by_test_id("storage-sample-run")).to_have_value(a.run)
    is_state(state, "none", "아직 요청하지 않았습니다")
    assert checks(a) == []
    button.click()
    is_state(state, "match", "정상: 비교한 파일이 모두 기준과 같음")
    expect(a.page.get_by_test_id("storage-sample-observed-at")).to_be_visible()
    shot(a, "match")
    assert checks(a) == [(True, 1, 0)]
    # Same size, other bytes: only reading the file can tell.
    (a.folder / "data.bin").write_bytes(ORIGINAL[::-1])
    expect(button).to_have_text("표본 점검 요청")
    button.click()
    is_state(state, "mismatch", "불일치: 기준과 다르거나 없는 파일이 있음")
    expect(state).to_contain_text("불일치 1개")
    expect(state).not_to_contain_text("정상:")
    shot(a, "mismatch")
    assert checks(a) == [(True, 1, 0), (False, 1, 1)]
    assert len(a.sent) == len(set(a.sent)) == 2


def test_a_file_over_1_mib_refuses_the_whole_check(screen):
    from playwright.sync_api import expect
    a = screen
    catalogue(a, "large.bin", b"x" * (MIB + 1))
    button, state = open_storage(a)
    for _ in range(2):
        with a.page.expect_response(lambda r: r.url.endswith("/storage-samples")) as refused:
            button.click()
        assert refused.value.status == 422 and refused.value.json()["code"] == "VERIFY-0030"
        is_state(state, "refused", "1 MiB를 넘는 파일이 있어 점검 전체가 거절됐습니다: large.bin.")
        expect(state).to_contain_text("7일 점검 경보도 꺼지지 않을 수 있습니다")
        expect(button).to_be_enabled()
    shot(a, "refused")
    assert checks(a) == []


def test_a_lost_answer_is_continued_with_the_same_request(screen):
    from playwright.sync_api import expect
    a, seen = screen, []
    button, state = open_storage(a)

    def lose(route):
        seen.append(route.fetch().status)
        route.abort()

    a.page.route("**/storage-samples", lose)
    button.click()
    is_state(state, "unknown", "결과를 모름")
    shot(a, "unknown")
    stop_routing(a.page, "**/storage-samples")
    assert seen == [201] and checks(a) == [(True, 1, 0)]
    expect(button).to_have_text("같은 요청으로 다시 확인")
    button.click()
    is_state(state, "match", "정상")
    assert checks(a) == [(True, 1, 0)]
    assert len(a.sent) == 2 and len(set(a.sent)) == 1


def test_only_the_person_who_registered_the_folder_can_ask(screen):
    from playwright.sync_api import expect
    a = screen
    button, _ = open_storage(a, "alice")
    expect(button).to_be_disabled()
    expect(a.page.get_by_test_id("storage-sample-blocked")).to_contain_text("폴더를 등록한 사용자만 요청할 수 있고")
    assert a.sent == [] and checks(a) == []


@pytest.mark.parametrize("screen,code,words", [
    ("server_not_set", "SYS-0001", "이 서버에 표본 점검이 설정되지 않았습니다"),
    ("node_not_set", "NODE-0030", "노드에 이 폴더의 표본 점검이 설정되지 않았을 수 있습니다"),
], indirect=["screen"], ids=["server_not_set", "node_not_set"])
def test_a_missing_setting_is_explained_and_records_nothing(screen, code, words):
    a = screen
    button, state = open_storage(a)
    with a.page.expect_response(lambda r: r.url.endswith("/storage-samples")) as refused:
        button.click()
    assert refused.value.status == 503 and refused.value.json()["code"] == code, refused.value.text()
    is_state(state, "refused", words)
    shot(a, "refused")
    assert checks(a) == []
