"""Exercise two distinct recovery checkpoints and three real bounded executions."""
import os
import time
import pytest
from test_workspace_start import first, remote, storage, node_runtime, approval
from test_server_container import business_login

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv("INV_LIVE_WORKSPACE_BROWSER") != "1", reason="dedicated production Chromium lane")]


def test_two_resume_attempts(first, tmp_path, monkeypatch, business_login, record_property):
    from playwright.sync_api import expect
    from inv.dispatch import DeliveryQueue, DeliveryWorker
    from inv.leases import fence
    from inv.workspace_files import PrivateTree, RestoreGenerations
    from inv.workspace_recovery import WorkspaceRecovery
    from test_workspace_start import prepare, enqueue, run
    from test_workspace_api import approve
    from test_configured_workspace_writes import configured
    from live_workspace_browser import browser_server

    a = first
    source = tmp_path / "checkpoint-source"
    source.mkdir(mode=0o700)
    (source / "src").mkdir(mode=0o700)
    root = tmp_path / "restores"
    root.mkdir(mode=0o700)
    recovery = WorkspaceRecovery(a.storage, RestoreGenerations(root))
    # First and second executions fail, each with its own fenced checkpoint.
    # The third runs the corrected file from the second checkpoint.
    a.prepare_input["workload"]["command"] = [
        "/usr/local/bin/python3", "-B", "-c",
        "from pathlib import Path;raise SystemExit(0 if Path('src/ready').exists() else 7)"]
    with configured(a,tmp_path,monkeypatch,business_login,record_property):
        prepare(a)
        approve(a)
        initial = enqueue(a)
        assert initial.status_code == 202
        command = initial.json()["commandId"]
        with browser_server(a,recover=True) as page_for:
            step = a.prepare_input["stepId"]
            for number in (1,2):
                queue = DeliveryQueue(a.e.db)
                # The UI polls under a short Run lock. The dispatcher uses SKIP LOCKED.
                deadline = time.monotonic()+8
                delivery = queue.acquire(a.e.tenant,command_id=command)
                while delivery is None and time.monotonic() < deadline:
                    time.sleep(0.1)
                    delivery = queue.acquire(a.e.tenant,command_id=command)
                assert delivery is not None, f"dispatch unavailable for attempt {number}"
                with a.e.db.transaction(a.e.tenant) as conn:
                    leases = conn.execute(
                        "SELECT * FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                        (a.run["runId"],)).fetchall()
                file = source / "src" / ("ready" if number==2 else "pending")
                file.write_text("synthetic")
                file.chmod(0o600)
                recovery.checkpoint(a.e.tenant,a.e.project,a.run["runId"],a.workspace_id,
                                    step,PrivateTree(source),proofs={r["lease_id"]:fence(r) for r in leases})
                result = a.delivery.deliver(delivery.node,delivery.envelope)
                assert result["receipt"]["processStarted"] and result["receipt"]["exitCode"] == 7
                assert queue.finish(delivery) == "stopped"
                # Recover before terminal output ingestion, while the physical execution is stopped.
                current = run(a)
                assert current["attempt"] == number and current["state"] == "running"
                a.e.runs.transition(a.e.tenant,a.run["runId"],"recovering",expected_version=current["version"])
                page = page_for()
                with page.expect_response(lambda r:r.url.endswith("/resume/prepare")) as prepared:
                    page.get_by_test_id("resume-prepare").click()
                assert prepared.value.status == 201
                a.prepared = prepared.value.json()
                ref = a.prepared["workload"]["workspaceResume"]
                assert ref["stepId"] != step and ref["checkpointAttempt"] == number
                step = ref["stepId"]
                # Two other people find the resume request in their own list and approve it on screen.
                approval_id = a.prepared["approval"]["approvalId"]
                for person in ("alice","bob"):
                    voter = page_for(person,approver=True)
                    voter.get_by_test_id(f"approval-item-{approval_id}").click()
                    confirm = voter.get_by_role("button",exact=True,
                                                      name="승인 확정" if person == "alice" else "2차 최종 승인 확정")
                    expect(confirm).to_be_enabled()
                    with voter.expect_response(lambda r:r.url.endswith(f"/approvals/{approval_id}/decision")) as voted:
                        confirm.click()
                    assert voted.value.status == 200
                    assert voted.value.json()["status"] == ("pending" if person == "alice" else "approved")
                    voter.close()
                with page.expect_response(lambda r:r.url.endswith("/resume/enqueue")) as queued:
                    page.get_by_test_id("resume-enqueue").click()
                assert queued.value.status == 202
                assert queued.value.json()["resumeId"] == a.prepared["resumeId"]
                command = queued.value.json()["commandId"]
                if number == 1:
                    page.close()
            worker = DeliveryWorker(a.e.db,a.delivery,output_provider=a.storage.provider)
            deadline = time.monotonic()+8
            outcome = worker.once(a.e.tenant,command_id=command)
            while outcome == "idle" and time.monotonic() < deadline:
                time.sleep(0.1)
                outcome = worker.once(a.e.tenant,command_id=command)
            assert outcome == "stopped"
            assert run(a)["attempt"] == 3 and run(a)["state"] == "succeeded"
            expect(page.get_by_test_id("resume-progress")).to_contain_text("succeeded", timeout=15000)
