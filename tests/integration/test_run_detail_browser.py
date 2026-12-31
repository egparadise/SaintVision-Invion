"""The log, attempt and seal tabs of a Run, pressed on screen after real Node executions.

The server, PostgreSQL, the Node and the stored files are real and no answer is faked. A test
changes the database or a stored file only where that change is the case under test, and says so.
"""

import hashlib
import json
import sys
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

import psycopg
import pytest

from business_start_support import approve as vote, call, new_request, own, prepare
from db_integrity import suspended_triggers
from test_approval_browser import ROOT, pytestmark as browser_marks
from test_approvals import approval  # noqa: F401
from test_business_resume_browser import open_run, person, portal  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_node_runtime import node_runtime  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_workspace_start import first  # noqa: F401

pytestmark = [*browser_marks, pytest.mark.skipif(sys.platform != "linux", reason="Linux Workspace Node")]

PRINTS = """import sys
sys.stdout.buffer.write('first line of the run\\n둘째 줄\\n'.encode())
sys.stderr.buffer.write('a warning of the run\\n'.encode())
""".encode()


def execute(a, program, state):
    """One program, requested, approved by two people and run on the real Node to its end."""
    from inv.dispatch import DeliveryWorker
    a.node.runtime.observe()
    run, body = new_request(a, files={"app.py": program})
    body["workload"]["command"].append("app.py")
    body["workload"]["resources"] = a.node.workload["resources"]
    body["workload"]["timeoutSeconds"] = 10
    prepared = prepare(a, run, body, status=201).json()
    vote(a, prepared["approval"])
    call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", {
        "startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
        "expectedVersion": prepared["run"]["version"]}, status=202)
    DeliveryWorker(a.e.db, a.node.delivery, output_provider=a.node.storage.provider).once(a.e.tenant)
    assert call(a, "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == state
    return run


def open_tab(a, run, tab, path):
    """Press a tab and return what the server answered to the read that the tab makes."""
    # From another tab, so that pressing this one always reads again.
    a.page.get_by_test_id("tab-attempts" if tab == "logs" else "tab-logs").click()
    with a.page.expect_response(lambda r: r.url.split("?")[0].endswith(f"/runs/{run}/{path}")) as answer:
        a.page.get_by_test_id(f"tab-{tab}").click()
    return answer.value


def note(name, value):
    """What was seen, kept beside the verdict."""
    (ROOT / ".work").mkdir(exist_ok=True)
    (ROOT / ".work" / f"run-detail-{name}.json").write_text(
        json.dumps(value, indent=1, ensure_ascii=False), encoding="utf-8")


LOG_PARTS = ("run-log-stdout", "run-log-stderr", "run-log-empty", "run-logs-absent", "run-logs-error")


def only(page, *shown):
    from playwright.sync_api import expect
    for part in LOG_PARTS:
        expect(page.get_by_test_id(part)).to_have_count(1 if part in shown else 0)


@contextmanager
def unreadable_result(a, run):
    """The stored result is marked as being deleted, so the real server refuses to vouch for it."""
    change = """UPDATE inv.storage_objects SET state=%s WHERE object_id=(SELECT p.object_id
        FROM inv.result_commitments p JOIN inv.execution_attempts x USING(tenant_id,command_id)
        WHERE x.run_id=%s)"""
    with psycopg.connect(a.e.owner, autocommit=True) as conn, suspended_triggers(conn, "inv.storage_objects"):
        assert conn.execute(change, ("deleting", run)).rowcount == 1
        try:
            yield
        finally:
            conn.execute(change, ("ready", run))


def test_the_log_tab_tells_printed_silent_absent_and_failed_apart(portal):  # noqa: F811
    from playwright.sync_api import expect
    a, page = portal, portal.page
    printed = execute(a, PRINTS, "succeeded")
    silent = execute(a, b"pass\n", "succeeded")
    failed = execute(a, b"print('before the failure')\nraise SystemExit(3)\n", "failed")

    with person(a, "requester"):
        open_run(a, printed)
        answer = open_tab(a, printed, "logs", "logs")
        assert answer.status == 200, answer.text()
        assert answer.json()["stdout"] == "first line of the run\n둘째 줄\n"
        assert answer.json()["stderr"] == "a warning of the run\n"
        only(page, "run-log-stdout", "run-log-stderr")
        assert page.get_by_test_id("run-log-stdout").text_content() == answer.json()["stdout"]
        assert page.get_by_test_id("run-log-stderr").text_content() == answer.json()["stderr"]
        expect(page.get_by_test_id("log-completed-at")).to_be_visible()

        open_run(a, silent)
        answer = open_tab(a, silent, "logs", "logs")
        assert answer.status == 200 and answer.json()["stdout"] == answer.json()["stderr"] == ""
        only(page, "run-log-empty")
        expect(page.get_by_test_id("run-log-empty")).to_contain_text("출력된 표준 출력 및 에러 로그가 없습니다")

        open_run(a, failed)
        answer = open_tab(a, failed, "logs", "logs")
        assert answer.status == 200 and answer.json()["stdout"] is None
        only(page, "run-logs-absent")
        expect(page.get_by_test_id("run-logs-absent")).to_contain_text(answer.json()["absentReason"])

        # The server itself refuses: the screen says the read failed, not that nothing was printed.
        with unreadable_result(a, silent):
            open_run(a, silent)
            refused = open_tab(a, silent, "logs", "logs")
            assert refused.status >= 400, refused.text()
            expect(page.get_by_test_id("run-logs-error")).to_contain_text("로그 조회 실패")
            only(page, "run-logs-error")
        # Reading again once the result is readable shows the true answer.
        page.get_by_test_id("tab-attempts").click()
        assert open_tab(a, silent, "logs", "logs").status == 200
        only(page, "run-log-empty")

        # The browser has no network: also a failed read. What it read before must not look current.
        open_run(a, printed)
        assert open_tab(a, printed, "logs", "logs").status == 200
        page.get_by_test_id("tab-attempts").click()
        page.context.set_offline(True)
        try:
            page.get_by_test_id("tab-logs").click()
            expect(page.get_by_test_id("run-logs-error")).to_contain_text("로그 조회 실패")
            note("logs", {
                "serverRefusal": {"status": refused.status, "code": refused.json().get("code")},
                "offlineError": page.get_by_test_id("run-logs-error").inner_text(),
                "earlierLogStillShownBesideTheError": page.get_by_test_id("run-log-stdout").count() == 1,
                "absentReason": answer.json()["absentReason"]})
        finally:
            page.context.set_offline(False)
    assert not a.errors


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_the_attempt_tab_matches_the_records_of_a_resumed_run(portal, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    from test_business_start_node import renewable_node
    from test_live_checkpoint_node import dispatch, until, worker_env

    a, page = portal, portal.page
    env = worker_env(a, renewable_node(a), tmp_path)
    run, path, workload = dispatch(a)
    stopped = until(a, env, path, "recovering", 95)
    # The resume itself is pressed on screen in test_business_resume_browser.py; here it only has to happen.
    point = call(a, "GET", path + "/start", status=200).json()["liveCheckpoint"]
    version, restore, checkout = stopped["version"], path + "/restores/" + str(uuid4()), str(uuid4())
    call(a, "POST", restore, {"workspaceId": a.workspace, "sourceAttempt": 1, "stepId": point["stepId"],
                              "expectedVersion": version}, status=201)
    call(a, "POST", restore + "/checkouts/" + checkout, {"expectedVersion": version}, status=201)
    lock = call(a, "POST", f"/v1/workspaces/{a.workspace}/edit-lock", {
        "projectId": a.project, "runId": run, "checkoutId": checkout, "expectedVersion": version}, status=201).json()
    binding = call(a, "POST", f"/v1/runs/{run}/bindings", {
        "projectId": a.project, "lockId": lock["lockId"], "prepare": {
            "checkoutId": checkout, "resumeId": str(uuid4()), "stepId": "next", "workload": workload,
            "expectedVersion": version}}, status=201).json()
    vote(a, binding["approval"])
    call(a, "POST", "/v1/bindings/" + binding["bindingId"] + "/enqueue", {}, status=202)
    assert until(a, env, path, "succeeded", 45)["attempt"] == 2

    # The records themselves, not the API that the screen reads.
    records = own(a, """SELECT a.attempt, a.started_at, x.node_id, x.command_id::text, s.receipt_id::text,
          s.envelope->>'exitCode', s.envelope->>'reason'
        FROM inv.run_attempts a JOIN inv.execution_attempts x USING(tenant_id,run_id,attempt)
        JOIN inv.node_stop_receipts s ON (s.tenant_id,s.command_id)=(x.tenant_id,x.command_id)
        WHERE a.run_id=%s ORDER BY a.attempt""", (run,))
    assert [row[0] for row in records] == [1, 2]
    assert records[0][3] != records[1][3] and (records[1][5], records[1][6]) == ("0", "exited")
    assert (records[0][5], records[0][6]) != ("0", "exited")

    with person(a, "requester"):
        open_run(a, run)
        assert open_tab(a, run, "attempts", "attempts").status == 200
        rows = page.locator('[data-testid^="run-attempt-row-"]')
        expect(rows).to_have_count(2)
        seen = [[cell.strip() for cell in row.locator("td").all_text_contents()] for row in rows.all()]
        note("attempts", {"screen": seen, "records": [[str(v) for v in row] for row in records]})
        for cells, (attempt, started, node, command, receipt, code, reason) in zip(seen, records):
            assert cells[0] == f"#{attempt}" and cells[1] == node
            assert datetime.fromisoformat(cells[2]) == started
            assert cells[3] == (code if code is not None else "-")
            assert cells[4] == reason
            assert cells[5:] == [command, receipt]
        expect(page.get_by_test_id("run-attempts-source-badge")).to_contain_text("총 2건")
        expect(page.get_by_test_id("tab-attempts")).to_contain_text("시도 이력 (2)")
        for part in ("run-attempts-error", "run-attempts-empty"):
            expect(page.get_by_test_id(part)).to_have_count(0)
    assert not a.errors


def seal(a, run):
    return call(a, "POST", f"{a.base}/runs/{run}/record", {"roles": {}}, "alice", status=200).json()


def stored(a, run):
    """The file that holds the committed result of this Run, and what the server recorded about it."""
    (locator, digest, size), = own(a, """SELECT o.locator, o.content_hash, o.size_bytes
        FROM inv.storage_objects o
        JOIN inv.result_commitments p USING(tenant_id,project_id,object_id)
        JOIN inv.execution_attempts x ON (x.tenant_id,x.command_id)=(p.tenant_id,p.command_id)
        WHERE x.run_id=%s""", (run,))
    file = a.node.storage.provider.root / locator
    assert hashlib.sha256(file.read_bytes()).hexdigest() == digest
    return file, digest, size


def pins(a, run):
    return call(a, "GET", f"{a.base}/runs/{run}/record/artifacts", status=200).json()["items"]


def sealed_with_files(a):
    """A sealed run with at least one sealed file: (run, artifact ids, stored file, who listed the file).

    When the product lists no file for a real run, the test writes that one row itself, about the
    stored result, so that the check behind the button can still be tried.
    """
    from saintvision.ids import new_id
    run = execute(a, PRINTS, "succeeded")
    seal(a, run)
    listed = pins(a, run)
    if listed:
        return run, [item["artifactId"] for item in listed], stored(a, run)[0], "product"
    run = execute(a, PRINTS, "succeeded")
    file, digest, size = stored(a, run)
    own(a, """INSERT INTO public.artifacts (artifact_id, tenant_id, run_id, name, media_type, status,
          byte_size, checksum_sha256, verified_at, created_at, version)
        VALUES (%s,%s,%s,'output.json','application/json','active',%s,%s,now(),now(),1)""",
        (new_id("artifact"), str(a.e.tenant), run, size, digest))
    seal(a, run)
    return run, [item["artifactId"] for item in pins(a, run)], file, "test"


def verify(a, artifact):
    """Press the button of one sealed file: the server's status, its answer and the mark on screen."""
    with a.page.expect_response(lambda r: r.url.endswith(f"/artifacts/{artifact}/verify")) as answer:
        a.page.get_by_test_id(f"seal-verify-btn-{artifact}").click()
    if answer.value.status != 200:
        a.page.get_by_test_id("seal-artifacts-section").get_by_text("오류:").first.wait_for()
        return {"status": answer.value.status, "verified": None, "tone": "error", "text": ""}
    mark = a.page.locator(f'[data-testid="seal-artifact-verify-status-{artifact}"][data-tone]')
    mark.wait_for()
    return {"status": 200, "verified": answer.value.json()["verified"],
            "tone": mark.get_attribute("data-tone"), "text": mark.inner_text()}


def check_before_and_after(a, name, change):
    """Every sealed file matches; then the test alters the stored file and every button is pressed again."""
    page = a.page
    run, artifacts, file, listed_by = sealed_with_files(a)
    assert artifacts
    download = f"{a.base}/runs/{run}/artifacts/content?path=app.py"
    assert call(a, "GET", download, status=200).content == PRINTS
    with person(a, "requester"):
        open_run(a, run)
        assert open_tab(a, run, "seal", "record").status == 200
        before = [verify(a, artifact) for artifact in artifacts]
        assert all(b["verified"] is True and b["tone"] == "match" and "불일치" not in b["text"] for b in before), before
        change(file)
        refused = call(a, "GET", download)
        assert refused.status_code >= 400, "the download route must notice the altered file"
        with page.expect_response(lambda r: r.url.endswith(f"/runs/{run}/record")):
            page.get_by_test_id("seal-record-refresh-btn").click()
        after = [verify(a, artifact) for artifact in artifacts]
        note(name, {"listedBy": listed_by, "before": before, "after": after,
                    "download": {"status": refused.status_code, "code": refused.json().get("code")}})
    assert not a.errors
    return after


def test_every_sealed_run_with_result_files_offers_the_check(portal):  # noqa: F811
    from playwright.sync_api import expect
    a, page = portal, portal.page
    run = execute(a, PRINTS, "succeeded")
    record = seal(a, run)
    files = call(a, "GET", f"{a.base}/runs/{run}/artifacts", status=200).json()["artifacts"]
    assert files
    with person(a, "requester"):
        open_run(a, run)
        assert open_tab(a, run, "seal", "record").status == 200
        expect(page.get_by_test_id("seal-record-id")).to_contain_text(record["recordId"])
        section = page.get_by_test_id("seal-artifacts-section")
        expect(section).to_be_visible()
        shown, buttons = section.inner_text(), page.locator('[data-testid^="seal-verify-btn-"]').count()
        note("sealed-files", {"resultFiles": len(files), "buttons": buttons, "screen": shown})
    assert not a.errors
    assert buttons >= 1, f"{len(files)} result file(s) but no check button. The screen says: {shown}"


def test_a_sealed_run_without_a_result_file_says_so(portal):  # noqa: F811
    from playwright.sync_api import expect
    a, page = portal, portal.page
    run = execute(a, b"raise SystemExit(3)\n", "failed")
    assert call(a, "GET", f"{a.base}/runs/{run}/artifacts", status=200).json()["artifacts"] == []
    record = seal(a, run)
    assert record["finalState"] == "failed" and pins(a, run) == []
    with person(a, "requester"):
        open_run(a, run)
        assert open_tab(a, run, "seal", "record").status == 200
        expect(page.get_by_test_id("seal-record-id")).to_contain_text(record["recordId"])
        expect(page.get_by_test_id("seal-final-state")).to_contain_text("failed")
        expect(page.get_by_test_id("seal-artifacts-section")).to_contain_text("봉인된 아티팩트가 없습니다")
        expect(page.locator('[data-testid^="seal-verify-btn-"]')).to_have_count(0)
        for part in ("seal-artifacts-error", "seal-record-error-banner", "seal-record-unsealed-notice"):
            expect(page.get_by_test_id(part)).to_have_count(0)
    assert not a.errors


def test_a_stored_file_changed_after_sealing_is_not_shown_as_a_match(portal):  # noqa: F811
    def change(file):
        original = file.read_bytes()
        file.chmod(0o600)
        file.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        file.chmod(0o400)

    after = check_before_and_after(portal, "changed-file", change)
    assert all(row["verified"] is False and row["tone"] == "mismatch" for row in after), after


def test_a_stored_file_gone_after_sealing_is_not_shown_as_a_match(portal):  # noqa: F811
    after = check_before_and_after(portal, "missing-file", lambda file: file.unlink())
    # A mismatch or a failed check are both honest; a match is not.
    assert all(row["tone"] in ("mismatch", "error") for row in after), after


def test_a_checksum_changed_in_the_records_is_shown_as_a_mismatch(portal):  # noqa: F811
    a = portal
    run, (artifact, *_), _, _ = sealed_with_files(a)
    own(a, "UPDATE public.artifacts SET checksum_sha256=%s WHERE artifact_id=%s", ("0" * 64, artifact))
    with person(a, "requester"):
        open_run(a, run)
        assert open_tab(a, run, "seal", "record").status == 200
        seen = verify(a, artifact)
    assert seen["verified"] is False and seen["tone"] == "mismatch" and "불일치" in seen["text"], seen
    assert not a.errors
