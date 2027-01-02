"""Card 25 rows 29, 32 and 52 from a new official installation.

Every run, seal, folder and check is made by the product's screens, its API or its operator's commands.
No answer is replaced. A test breaks something only where that is the case under test, and lists it in
faultInjections of its report.
"""

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg

from fresh_install import MIB, fresh_install, open_run, run_program
from inv.storage_sampling import canonical
from test_next_core_resume_journey import OUT_DIR, pytestmark as journey_marks
from test_run_detail_browser import PRINTS, only, open_tab, verify
from official_install import run_cli
from test_storage_sample_browser import is_state
from browser_routing import stop_routing

pytestmark = [*journey_marks]  # the same runner, tools and services as the release journey
ORIGINAL = b"synthetic contributed bytes\n" * 64


def installed(test):
    """Run the test inside the installation, so that its failure reaches the report and the screenshots.

    A fixture is not told that the test failed, and would write PASS into the report.
    """
    def run(monkeypatch, tmp_path):
        with fresh_install(monkeypatch, tmp_path, OUT_DIR / test.__name__) as a:
            test(a)
    run.__name__ = test.__name__
    return run


def remove_member(a, actor):
    """Take a person out of the project by the public API.

    While that person's screen is being read, the server may refuse at once and say that the same request can
    be sent again. Only that answer is followed, with the same key, at most five times, and it is counted.
    """
    key, refusals = uuid4().hex, []
    for wait in (0.1, 0.2, 0.4, 0.8, 1.6, None):
        answer = a.api("requester", "DELETE", f"{a.base}/members/{a.users[actor]}", key=key)
        if answer.status_code == 200:
            break
        said = answer.json()
        refusals.append([answer.status_code, said.get("code"), said.get("detail")])
        a.seen.setdefault("removalRefused", {})[actor] = refusals
        assert (answer.status_code, said.get("code"), said.get("retryable")) == (503, "SYS-0001", True), answer.text
        assert wait is not None, refusals
        time.sleep(wait)


def fault(a, what, how):
    a.faults.append({"what": what, "how": how})


@contextmanager
def held(a, run):
    """Another transaction holds the Run's record. It writes nothing; the real server gives up waiting."""
    with psycopg.connect(a.owner) as conn:
        assert conn.execute("SELECT 1 FROM inv.runs WHERE run_id=%s FOR UPDATE", (run,)).fetchone()
        try:
            yield
        finally:
            conn.rollback()


@installed
def test_row29_logs(a):
    from playwright.sync_api import expect
    printed = run_program(a, "printed", PRINTS.decode(), "succeeded")
    silent = run_program(a, "silent", "pass\n", "succeeded")
    failed = run_program(a, "failed", "print('before the failure')\nraise SystemExit(3)\n", "failed")
    page = a.login("requester")

    open_run(page, printed)
    answer = open_tab(a, printed, "logs", "logs")
    assert answer.status == 200, answer.text()
    said = answer.json()
    assert (said["stdout"], said["stderr"]) == ("first line of the run\n둘째 줄\n", "a warning of the run\n")
    only(page, "run-log-stdout", "run-log-stderr")
    assert page.get_by_test_id("run-log-stdout").text_content() == said["stdout"]
    assert page.get_by_test_id("run-log-stderr").text_content() == said["stderr"]
    expect(page.get_by_test_id("log-completed-at")).to_be_visible()
    a.shot("printed")

    open_run(page, failed)
    answer = open_tab(a, failed, "logs", "logs")
    assert answer.status == 200 and answer.json()["stdout"] is None and answer.json()["absentReason"]
    only(page, "run-logs-absent")
    expect(page.get_by_test_id("run-logs-absent")).to_contain_text(answer.json()["absentReason"])
    a.seen["absentReason"] = answer.json()["absentReason"]
    a.shot("absent")

    # The server itself refuses the first read of this run: a failed read, not an empty log.
    open_run(page, silent)
    fault(a, "the server cannot read the Run in time",
          "a second transaction holds the Run row with SELECT FOR UPDATE and writes nothing")
    with held(a, silent):
        refused = open_tab(a, silent, "logs", "logs")
        assert refused.status == 503, refused.text()
        expect(page.get_by_test_id("run-logs-error")).to_contain_text("로그 조회 실패")
        only(page, "run-logs-error")
        a.seen["serverBusy"] = {"status": 503, "code": refused.json().get("code"),
                                "screen": page.get_by_test_id("run-logs-error").inner_text()}
        a.shot("refused")
    # The same run read again shows the true answer: it printed nothing.
    answer = open_tab(a, silent, "logs", "logs")
    assert answer.status == 200 and answer.json()["stdout"] == answer.json()["stderr"] == ""
    only(page, "run-log-empty")
    expect(page.get_by_test_id("run-log-empty")).to_contain_text("출력된 표준 출력 및 에러 로그가 없습니다")
    a.shot("silent")

    # No network: what was read before stays, but is called an earlier answer.
    open_run(page, printed)
    assert open_tab(a, printed, "logs", "logs").status == 200
    page.get_by_test_id("tab-attempts").click()
    fault(a, "the browser has no network", "Chromium is set offline")
    page.context.set_offline(True)
    try:
        page.get_by_test_id("tab-logs").click()
        expect(page.get_by_test_id("run-logs-error")).to_contain_text("로그 조회 실패")
        expect(page.get_by_test_id("run-log-stdout")).to_have_count(1)
        expect(page.get_by_test_id("run-logs-earlier")).to_contain_text("이전에 읽은 값")
        a.seen["offline"] = page.get_by_test_id("run-logs-error").inner_text()
        a.shot("offline")
    finally:
        page.context.set_offline(False)

    # A person taken out of the project through the product: the server refuses, and the screen says so.
    other = SimpleNamespace(page=a.login("approver2"))
    open_run(other.page, printed)
    assert open_tab(other, printed, "logs", "logs").status == 200
    open_run(other.page, silent)
    remove_member(a, "approver2")
    refused = open_tab(other, silent, "logs", "logs")
    assert refused.status == 403, refused.text()
    expect(other.page.get_by_test_id("run-logs-error")).to_contain_text("로그 조회 실패")
    only(other.page, "run-logs-error")
    a.seen["removedMember"] = {"status": 403, "code": refused.json().get("code"),
                               "screen": other.page.get_by_test_id("run-logs-error").inner_text()}
    a.shot("removed-member", other.page)

    # The same, but this person had read the log before. What stays on screen is recorded, not judged here.
    reader = SimpleNamespace(page=a.login("approver1"))
    open_run(reader.page, printed)
    assert open_tab(reader, printed, "logs", "logs").status == 200
    expect(reader.page.get_by_test_id("run-log-stdout")).to_have_count(1)
    remove_member(a, "approver1")
    refused = open_tab(reader, printed, "logs", "logs")
    assert refused.status == 403, refused.text()
    expect(reader.page.get_by_test_id("run-logs-error")).to_contain_text("로그 조회 실패")
    a.seen["removedAfterReading"] = {
        "status": 403, "code": refused.json().get("code"),
        "screen": reader.page.get_by_test_id("run-logs-error").inner_text(),
        "earlierOutputStillShown": reader.page.get_by_test_id("run-log-stdout").count() == 1,
        "calledEarlier": reader.page.get_by_test_id("run-logs-earlier").count() == 1}
    a.shot("removed-after-reading", reader.page)


def sealed_page(a, page, run):
    """Read the seal tab again and return what the server listed for this run."""
    with page.expect_response(lambda r: r.url.split("?")[0].endswith(f"/runs/{run}/record/artifacts")) as listed:
        page.get_by_test_id("seal-record-refresh-btn").click()
    assert listed.value.status == 200, listed.value.text()
    return [item["artifactId"] for item in listed.value.json()["items"]]


@installed
def test_row32_sealed_files(a):
    from playwright.sync_api import expect
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    empty = run_program(a, "failed", "raise SystemExit(3)\n", "failed")
    page = a.login("requester")

    open_run(page, run)
    open_tab(a, run, "seal", "record")
    expect(page.get_by_test_id("seal-record-unsealed-notice")).to_be_visible()
    expect(page.locator('[data-testid^="seal-verify-btn-"]')).to_have_count(0)
    a.shot("unsealed")
    record = a.api("approver1", "POST", f"{a.base}/runs/{run}/record", {"roles": {}}, 200).json()
    artifacts = sealed_page(a, page, run)
    assert artifacts
    expect(page.get_by_test_id("seal-record-id")).to_contain_text(record["recordId"])
    expect(page.locator('[data-testid^="seal-artifact-row-"]')).to_have_count(len(artifacts))

    # Where the product itself put the committed result of this run.
    (locator, digest), = a.query("""SELECT o.locator,o.content_hash FROM inv.storage_objects o
        JOIN inv.result_commitments p USING(tenant_id,project_id,object_id)
        JOIN inv.execution_attempts x ON (x.tenant_id,x.command_id)=(p.tenant_id,p.command_id)
        WHERE x.run_id=%s""", run)
    file = a.snapshots / locator
    original = file.read_bytes()
    assert hashlib.sha256(original).hexdigest() == digest
    download = f"{a.base}/runs/{run}/artifacts/content?path=scripts/run_demo.py"
    assert a.api("requester", "GET", download, status=200).content == PRINTS

    def put(raw):
        if file.exists():
            file.chmod(0o600)
        file.write_bytes(raw)
        file.chmod(0o400)

    def check(name):
        assert sealed_page(a, page, run) == artifacts
        rows = [verify(a, artifact) for artifact in artifacts]
        a.seen[name] = {"screen": rows, "downloadStatus": a.api("requester", "GET", download).status_code}
        a.shot(name)
        return rows

    def matches(name):
        rows = check(name)
        assert all(r["verified"] is True and r["tone"] == "match" and "불일치" not in r["text"] for r in rows), rows
        assert a.seen[name]["downloadStatus"] == 200

    matches("match")
    fault(a, "the stored result changed after sealing", "one bit of the stored file is flipped, its size kept")
    put(original[:-1] + bytes([original[-1] ^ 1]))
    rows = check("changed")
    assert all(r["verified"] is False and r["tone"] == "mismatch" for r in rows), rows
    assert a.seen["changed"]["downloadStatus"] >= 400
    put(original)
    matches("restored")
    fault(a, "the stored result is gone after sealing", "the stored file is removed")
    file.unlink()
    rows = check("missing")
    assert all(r["status"] == 503 and r["tone"] == "error" for r in rows), rows
    assert a.seen["missing"]["downloadStatus"] >= 400
    put(original)
    matches("restored-again")
    fault(a, "the recorded checksum is wrong", "UPDATE of one public.artifacts.checksum_sha256 as the database owner")
    with psycopg.connect(a.owner) as conn:
        assert conn.execute("UPDATE public.artifacts SET checksum_sha256=%s WHERE artifact_id=%s",
                            ("0" * 64, artifacts[0])).rowcount == 1
    rows = check("checksum")
    assert rows[0]["verified"] is False and rows[0]["tone"] == "mismatch" and "불일치" in rows[0]["text"], rows
    assert all(r["verified"] is True for r in rows[1:]), rows

    # A failed run has no result file: sealed, and nothing to compare.
    page = a.login("requester")
    assert a.api("requester", "GET", f"{a.base}/runs/{empty}/artifacts", status=200).json()["artifacts"] == []
    record = a.api("approver1", "POST", f"{a.base}/runs/{empty}/record", {"roles": {}}, 200).json()
    open_run(page, empty)
    assert open_tab(a, empty, "seal", "record").status == 200
    expect(page.get_by_test_id("seal-record-id")).to_contain_text(record["recordId"])
    expect(page.get_by_test_id("seal-final-state")).to_contain_text("failed")
    expect(page.get_by_test_id("seal-artifacts-section")).to_contain_text("봉인된 아티팩트가 없습니다")
    expect(page.locator('[data-testid^="seal-verify-btn-"]')).to_have_count(0)
    for part in ("seal-artifacts-error", "seal-record-error-banner", "seal-record-unsealed-notice"):
        expect(page.get_by_test_id(part)).to_have_count(0)
    a.shot("sealed-without-files")


@installed
def test_row52_folder_samples(a):
    from playwright.sync_api import expect
    folder = a.tmp / "contributed"
    folder.mkdir()
    route = "/v1/storage/contributions"
    contribution = a.api("requester", "POST", route, {"nodeId": a.node, "declaredPath": str(folder)},
                         201).json()["contribution"]["contributionId"]
    a.api("requester", "POST", f"{route}/{contribution}/activation", {}, 200)

    def catalogue(name, content):
        (folder / name).write_bytes(content)
        return a.api("requester", "POST", a.base + "/storage/locations", {
            "contributionId": contribution, "kind": "dataset", "relativePath": name, "byteSize": len(content),
            "name": name, "version": "1"}, 201).json()["locationId"]

    def checks():
        return a.query("""SELECT healthy,sampled_count,mismatch_count FROM public.storage_checks
            WHERE contribution_id=%s ORDER BY checked_at""", contribution)

    location = catalogue("data.bin", ORIGINAL)
    run = a.api("requester", "POST", a.base + "/runs", {}, 201).json()["runId"]
    sent = []
    a.page.on("request", lambda r: sent.append(r.headers.get("idempotency-key"))
              if r.method == "POST" and r.url.endswith("/storage-samples") else None)

    # The result on screen comes from this second read, so what the server answered to it is kept too.
    reads = a.seen["resultReads"] = []
    a.page.on("response", lambda r: reads.append(r.status)
              if r.request.method == "GET" and "/storage-samples/" in r.url else None)

    def open_storage(actor="requester"):
        page = a.login(actor)
        page.get_by_test_id("header-tab-fabric").click()
        page.get_by_role("tab", name="스토리지 기여 원장").click()
        if actor == "requester":
            # The lists above the button move it while they load, and a click during that move hits nothing.
            expect(page.get_by_text("inv://datasets/data.bin@1/data.bin").first).to_be_visible()
            expect(page.get_by_test_id("storage-sample-folder")).to_have_value(contribution)
            expect(page.get_by_test_id("storage-sample-run")).to_have_value(run)
        return page.get_by_test_id("storage-sample-request-btn"), page.get_by_test_id("storage-sample-state")

    def press(button, name):
        with a.page.expect_response(lambda r: r.url.endswith("/storage-samples")) as answer:
            button.click()
        code = None if answer.value.ok else answer.value.json()["code"]
        a.seen[name] = {"status": answer.value.status, "code": code}
        return answer.value.status, code

    def seen(name, state):
        a.seen[name]["screen"] = state.inner_text()
        a.shot(name)

    # Neither end is set up for samples yet, as right after the installation. Each refusal records nothing.
    button, state = open_storage()
    is_state(state, "none", "아직 요청하지 않았습니다")
    assert press(button, "server-not-set") == (503, "SYS-0001")
    is_state(state, "refused", "이 서버에 표본 점검이 설정되지 않았습니다")
    seen("server-not-set", state)
    a.serve(storageSample={"caFile": str(a.tls["ca_file"]), "certificateFile": str(a.tls["certificate_file"]),
                           "keyFile": str(a.tls["key_file"])})
    button, state = open_storage()
    assert press(button, "node-not-set") == (503, "NODE-0030")
    is_state(state, "refused", "노드에 이 폴더의 표본 점검이 설정되지 않았을 수 있습니다")
    seen("node-not-set", state)
    assert checks() == []

    # The operator gives the Node this folder, then records the first expectation with the official command.
    (version,), = a.query("SELECT version FROM public.storage_contributions WHERE contribution_id=%s", contribution)
    policy = a.tmp / "storage-policy.json"
    policy.write_bytes(canonical(dict(channel=asdict(a.channels.snapshot(a.principal, observation_only=True)),
                                      contribution_id=contribution, root_version=version, root=str(folder))))
    policy.chmod(0o600)
    a.restart_node("--storage-policy", str(policy))
    expectation = ["tools/provision_storage_baseline.py"]
    for name, value in {
        "tenant": a.tenant, "project": a.project, "run": run, "node": a.node, "root": folder,
        "contribution": contribution, "location": location, "path": "data.bin", "size": len(ORIGINAL), "version": 1,
        "root-version": version, "sha256": hashlib.sha256(ORIGINAL).hexdigest(), "reason": "synthetic first sample",
    }.items():
        expectation += ["--" + name, str(value)]
    registered = json.loads(run_cli([*expectation, "--register"], env_extra=a.env).stdout)["registration"]
    assert json.loads(run_cli([*expectation, "--verify", registered, "--ca", str(a.tls["ca_file"]), "--cert",
                               str(a.tls["certificate_file"]), "--key", str(a.tls["key_file"])],
                              env_extra=a.env).stdout)["ready"] is True

    button, state = open_storage()
    sent.clear()
    assert press(button, "match") == (201, None)
    is_state(state, "match", "정상: 비교한 파일이 모두 기준과 같음")
    expect(a.page.get_by_test_id("storage-sample-observed-at")).to_be_visible()
    seen("match", state)
    assert checks() == [(True, 1, 0)]

    fault(a, "a contributed file changed", "the file is rewritten with other bytes of the same size")
    (folder / "data.bin").write_bytes(ORIGINAL[::-1])
    expect(button).to_have_text("표본 점검 요청")
    assert press(button, "mismatch") == (201, None)
    is_state(state, "mismatch", "불일치: 기준과 다르거나 없는 파일이 있음")
    expect(state).to_contain_text("불일치 1개")
    expect(state).not_to_contain_text("정상:")
    seen("mismatch", state)
    assert checks() == [(True, 1, 0), (False, 1, 1)]
    assert len(sent) == len(set(sent)) == 2
    (folder / "data.bin").write_bytes(ORIGINAL)

    # The real server records the check, but its answer does not reach the browser.
    fault(a, "the answer of one request is lost", "the real request is sent on and its answer is dropped")
    answered = []

    def lose(route):
        answered.append(route.fetch().status)
        route.abort()

    sent.clear()
    a.page.route("**/storage-samples", lose)
    button.click()
    is_state(state, "unknown", "결과를 모름")
    stop_routing(a.page, "**/storage-samples")
    a.seen["lost-answer"] = {"serverAnswered": answered}
    seen("lost-answer", state)
    recorded = checks()
    assert answered == [201] and recorded[2:] == [(True, 1, 0)]
    expect(button).to_have_text("같은 요청으로 다시 확인")
    assert press(button, "asked-again") == (200, None)
    is_state(state, "match", "정상")
    seen("asked-again", state)
    assert checks() == recorded and len(sent) == 2 and len(set(sent)) == 1

    # One file over 1 MiB refuses the whole check.
    catalogue("large.bin", b"x" * (MIB + 1))
    assert press(button, "too-large") == (422, "VERIFY-0030")
    is_state(state, "refused", "1 MiB를 넘는 파일이 있어 점검 전체가 거절됐습니다: large.bin.")
    expect(state).to_contain_text("7일 점검 경보도 꺼지지 않을 수 있습니다")
    seen("too-large", state)
    assert checks() == recorded

    # Only the person who registered the folder can ask, and only under a run that has not ended.
    sent.clear()
    other, _ = open_storage("approver1")
    expect(other).to_be_disabled()
    blocked = a.pages["approver1"].get_by_test_id("storage-sample-blocked")
    expect(blocked).to_contain_text("폴더를 등록한 사용자만 요청할 수 있고")
    a.seen["other-person"] = {"screen": blocked.inner_text()}
    a.shot("other-person", a.pages["approver1"])
    now = a.api("requester", "GET", f"{a.base}/runs/{run}", status=200).json()["version"]
    a.api("requester", "POST", f"{a.base}/runs/{run}/cancel", {"expectedVersion": now}, 200)
    a.page.get_by_test_id("storage-sample-reload-runs").click()
    blocked = a.page.get_by_test_id("storage-sample-blocked")
    expect(blocked).to_contain_text("끝나지 않은 실행이 없어 요청할 수 없습니다")
    expect(button).to_be_disabled()
    a.seen["no-open-run"] = {"screen": blocked.inner_text()}
    a.shot("no-open-run")
    assert sent == [] and checks() == recorded
    assert reads == [200, 200, 200], reads  # match, mismatch, and the lost answer asked again
