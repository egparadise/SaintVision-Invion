"""Open, edit and propose from a succeeded Run without changing anything it produced."""

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import sys
from uuid import uuid4

from db_integrity import suspended_triggers
from fastapi.testclient import TestClient
from inv.app import create_app
from inv.dispatch import DeliveryWorker
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.snapshots import checkpoint_content, checkpoint_digest, object_key
from inv.workspace_api import WorkspaceAPI
from inv.workspace_files import FORMAT, RestoreGenerations, canonical, decode_snapshot
from inv.workspace_git import WorkspaceGit
from inv.workspace_recovery import WorkspaceRecovery
from measurement_support import insert_measurement_psycopg
import psycopg
from psycopg.types.json import Jsonb
import pytest
from saintvision.ids import new_id as business_id
from test_approvals import approval, count
from test_node_delivery import remote
from test_node_runtime import node_runtime, active
from test_snapshots import published, storage
from test_workspace_api import approve
from test_workspace_start import business_first, enqueue, first, prepare, run

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux first Workspace execution"),
]

# Everything a finished Run, its lineage and a model release point at.
RESULT_TABLES = (
    "runs", "run_attempts", "execution_attempts", "execution_deliveries", "tool_claims",
    "node_stop_receipts", "result_commitments", "result_completions", "evidence",
    "checkpoints", "checkpoint_objects", "storage_objects", "resource_leases",
    "approval_requests", "approval_votes", "approval_dispatches",
)


def result_state(a):
    """Every row and stored byte of the result, as the database owner sees it."""
    with psycopg.connect(a.e.owner) as conn:
        rows = {
            table: sorted(
                row[0] for row in conn.execute(
                    f"SELECT to_jsonb(t)::text FROM inv.{table} t WHERE tenant_id=%s", (a.e.tenant,)
                )
            )
            for table in RESULT_TABLES
        }
        # Edits are recorded as new events of the Run; only that counter may grow.
        rows["runs"] = sorted(row[0] for row in conn.execute(
            "SELECT (to_jsonb(r)-'event_sequence')::text FROM inv.runs r WHERE tenant_id=%s", (a.e.tenant,)))
    root = a.storage.provider.root
    files = {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and path.name.startswith("obj-")
    }
    assert rows["result_completions"] and rows["evidence"] and rows["checkpoint_objects"] and files
    return rows, files, a.http.get(a.url + "/result", headers=a.headers()).json()


@contextmanager
def finished(a, tmp_path):
    root = tmp_path / "restores"
    root.mkdir(mode=0o700)
    a.service = WorkspaceAPI(a.e.db, a.working, a.runtime)
    a.service.recovery = a.recovery = WorkspaceRecovery(a.storage, RestoreGenerations(root))
    with TestClient(
        create_app(
            a.e.db, a.jwt.auth, workspace=a.service,
            object_stores=ObjectStoreRegistry([LocalObjectStore(a.storage.provider)]),
        ),
        raise_server_exceptions=False,
    ) as http:
        a.http.close()
        a.http = http
        prepare(a)
        approve(a)
        assert enqueue(a).status_code == 202
        worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.storage.provider)
        assert worker.once(a.e.tenant) == "stopped"
        a.run = run(a)
        assert (a.run["state"], a.run["attempt"]) == ("succeeded", 1) and active(a) == 0
        a.step = a.prepare_input["stepId"]
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve) "
                "VALUES(%s,%s,%s,true,false)", (a.e.tenant, a.e.project, a.jwt.subject("carol")),
            )
        yield a


@pytest.fixture
def succeeded(first, tmp_path):
    with finished(first, tmp_path) as a:
        yield a


@pytest.fixture
def released_from(business_first, tmp_path):
    with finished(business_first, tmp_path) as a:
        yield a


def cursor(a, actor="requester"):
    response = a.http.get(a.url + "/resumptions/current", headers=a.headers(actor))
    assert response.status_code == 200, response.text
    return response.json()


def restore(a, actor="requester", **changes):
    rid = str(uuid4())
    body = {"workspaceId": a.workspace_id, "sourceAttempt": 1, "stepId": a.step,
            "expectedVersion": a.run["version"], **changes}
    return rid, a.http.post(a.url + "/restores/" + rid, json=body, headers=a.headers(actor))


def checkout(a, restore_id, actor="requester"):
    return a.http.post(
        a.url + f"/restores/{restore_id}/checkouts/{uuid4()}",
        json={"expectedVersion": a.run["version"]}, headers=a.headers(actor),
    )


def opened(a, actor="requester"):
    rid, restored = restore(a, actor)
    assert restored.status_code == 201, restored.text
    response = checkout(a, rid, actor)
    assert response.status_code == 201, response.text
    return response.json()["checkoutId"]


def files_url(a, checkout_id):
    return a.url + "/checkouts/" + checkout_id + "/files"


def view(a, checkout_id, actor="requester"):
    response = a.http.get(files_url(a, checkout_id), headers=a.headers(actor))
    assert response.status_code == 200, response.text
    return response.json()


def edit(a, checkout_id, seen, text, actor="requester"):
    old = next(f for f in seen["snapshot"]["files"] if f["path"] == "src/app.py")
    return a.http.post(
        files_url(a, checkout_id), headers=a.headers(actor, key=str(uuid4())),
        json={"expectedRevision": seen["revision"], "expectedSha256": seen["sha256"], "changes": [{
            "path": "src/app.py", "expectedSha256": old["sha256"], "executable": False,
            "dataBase64": base64.b64encode(text).decode()}]},
    )


def refused(response, code, status=409):
    assert (response.status_code, response.json()["code"]) == (status, code), response.text


class Remote:
    """Only the remote host is replaced; intents, votes and dispatch use the real database."""

    alias, repository, branch, fingerprint = "sample", "owner/repo", "review", "f" * 64

    def __init__(self, project):
        self.project, self.published, self.commits = project, [], iter(["c" * 40, "d" * 40])

    def snapshot(self, commit, workspace):
        return canonical(
            {"format": FORMAT, "workspaceId": workspace, "directories": [], "files": []}), {}

    def publish(self, _operation, _head, changes):
        self.published.append(changes)
        return next(self.commits)

    def reconcile(self, _operation, _head, _raw, _workspace, candidate):
        return candidate


def git_people(a):
    """The proposer and two different people who may approve a Git change."""
    a.service.git_repositories = {"sample": Remote(a.e.project)}
    with psycopg.connect(a.e.owner) as conn:
        for actor in ("requester", "alice", "bob"):
            conn.execute(
                "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_git,can_approve) "
                "VALUES(%s,%s,%s,%s,%s)",
                (a.e.tenant, a.jwt.subject(actor), uuid4(), actor == "requester", actor != "requester"),
            )
    return a.service.git_repositories["sample"]


def publish(a, checkout_id, saved):
    """Propose the saved revision, approve it as two other people and push it."""
    proposal = a.http.post(
        a.url + "/checkouts/" + checkout_id + "/git", headers=a.headers(key=str(uuid4())),
        json={"alias": "sample", "mode": "push", "commit": "a" * 40,
              "expectedRevision": saved["revision"], "expectedSha256": saved["sha256"]},
    )
    assert proposal.status_code == 201, proposal.text
    intent = proposal.json()
    url = f"/v1/projects/{a.e.project}/git/{intent['operationId']}"
    refused(a.http.post(url + "/apply", headers=a.headers(), json={}), "AUTH-0071", 403)
    for actor in ("alice", "bob"):
        vote = a.http.post(url + "/votes", headers=a.headers(actor),
                           json={"contentDigest": intent["contentDigest"], "decision": "approve"})
        assert vote.status_code == 200, vote.text
    applied = a.http.post(url + "/apply", headers=a.headers(), json={})
    assert applied.status_code == 200 and applied.json()["phase"] == "completed", applied.text
    return url, applied.json()


def test_editing_and_publishing_leave_the_succeeded_result_untouched(succeeded):
    a = succeeded
    before = result_state(a)
    checkout_id = opened(a)
    original = view(a, checkout_id)
    _, stored = decode_snapshot(
        a.storage.restore(a.e.tenant, a.e.project, a.run["runId"], 1, a.step), a.workspace_id)
    assert original["revision"] == 0 and {
        f["path"]: base64.b64decode(f["dataBase64"]) for f in original["snapshot"]["files"]} == stored
    changed = edit(a, checkout_id, original, b"print('edited after success')\n")
    assert changed.status_code == 200, changed.text
    assert result_state(a) == before

    remote_git = git_people(a)
    url, applied = publish(a, checkout_id, changed.json())
    collection = f"/v1/projects/{a.e.project}/git"
    page = a.http.get(collection, params={"limit": 1}, headers=a.headers())
    assert page.status_code == 200, page.text
    item, = page.json()["items"]
    assert item == {"projectId": a.e.project, "runId": a.run["runId"],
                    "operationId": applied["operationId"], "branch": "review",
                    "repository": "owner/repo", "commit": "c" * 40,
                    "completedAt": item["completedAt"]}
    assert datetime.fromisoformat(item["completedAt"]).tzinfo
    assert a.http.get(collection, params={"after": item["operationId"]}, headers=a.headers()).json() == {
        "items": [], "nextCursor": None}
    assert a.http.get(collection, params={"after": "bad"}, headers=a.headers()).status_code == 422
    sent, = remote_git.published
    assert base64.b64decode(next(f["contents"] for f in sent["additions"] if f["path"] == "src/app.py")
                            ) == b"print('edited after success')\n"
    # A later edit changes neither the result nor the snapshot that was approved and published.
    assert edit(a, checkout_id, view(a, checkout_id), b"print('later')\n").status_code == 200
    assert a.http.get(url, headers=a.headers()).json() == applied
    assert result_state(a) == before
    # Resuming stays impossible: only a recovering Run may prepare another attempt.
    resume = a.http.post(a.url + "/resume/prepare", headers=a.headers(key="resume"), json={
        "checkoutId": checkout_id, "resumeId": str(uuid4()), "stepId": "again",
        "workload": a.workload, "expectedVersion": a.run["version"]})
    assert resume.status_code == 409, resume.text
    assert count(a, "workspace_resumptions") == 0 and result_state(a) == before


def release_state(a):
    """The release, the edges it names, the recorded commit and the push that proves it."""
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(a.e.tenant),))
        rows = {
            table: sorted(row[0] for row in conn.execute(
                f"SELECT to_jsonb(t)::text FROM {table} t WHERE tenant_id=%s", (a.e.tenant,)))
            for table in ("public.models", "public.model_versions", "public.model_lineage",
                          "public.code_commits", "inv.model_version_measurements")
        }
        rows["push"] = conn.execute(
            "SELECT to_jsonb(g)::text FROM inv.git_operations g WHERE operation_id=%s", (a.operation,)
        ).fetchone()[0]
        confirmed = conn.execute(
            "SELECT public.model_execution_confirmed(%s)", (a.model_version_id,)).fetchone()[0]
    assert all(rows.values()) and confirmed is True
    with WorkspaceGit(a.service).model_source(
        a.e.tenant, a.jwt.subject("requester"), a.e.project, a.operation
    ) as source:
        return rows, source


def test_a_model_release_keeps_its_rows_and_commit_when_its_run_is_edited_again(released_from):
    a = released_from
    git_people(a)
    checkout_id = opened(a)
    saved = edit(a, checkout_id, view(a, checkout_id), b"print('released')\n")
    assert saved.status_code == 200, saved.text
    _, pushed = publish(a, checkout_id, saved.json())
    a.operation = pushed["operationId"]
    assert pushed["result"]["commit"] == "c" * 40

    # A release of this Run that names the commit its editor published.
    model, a.model_version_id, commit_id = (
        business_id(kind) for kind in ("model", "model_version", "commit"))
    now, sha = datetime.now(timezone.utc), hashlib.sha256(b"weights").hexdigest()
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("INSERT INTO public.models(model_id,tenant_id,project_id,name) VALUES(%s,%s,%s,'edited')",
                     (model, a.e.tenant, a.e.project))
        measured = insert_measurement_psycopg(
            conn, tenant_id=a.e.tenant, model_version_id=a.model_version_id, sha256=sha, byte_size=7,
            project_id=a.e.project, observed_at=now - timedelta(minutes=1))
        conn.execute(
            "INSERT INTO public.model_versions(model_version_id,tenant_id,model_id,version,stage,content_sha256,"
            "byte_size,uri,verified_at,verified_measurement_id,retention_pinned_until,produced_by_run_id) "
            "VALUES(%s,%s,%s,'1.0.0','released',%s,7,'inv://models/edited@1.0.0',%s,%s,%s,%s)",
            (a.model_version_id, a.e.tenant, model, sha, now, measured, now + timedelta(days=30),
             a.run["runId"]))
        conn.execute("INSERT INTO public.code_commits(commit_id,tenant_id,repository,commit_sha,dirty) "
                     "VALUES(%s,%s,%s,%s,false)",
                     (commit_id, a.e.tenant, "owner/repo", pushed["result"]["commit"]))
        conn.execute("INSERT INTO public.model_lineage(tenant_id,model_version_id,kind,subject_id,relation) "
                     "VALUES(%s,%s,'code_commit',%s,'derived_from')",
                     (a.e.tenant, a.model_version_id, commit_id))
    before = release_state(a), result_state(a)
    assert before[0][1] == ("owner/repo", "review", "c" * 40)

    changed = edit(a, checkout_id, view(a, checkout_id), b"print('after the release')\n")
    assert changed.status_code == 200, changed.text
    assert (release_state(a), result_state(a)) == before
    _, later = publish(a, checkout_id, changed.json())
    assert later["result"]["commit"] == "d" * 40 and later["operationId"] != a.operation
    path = f"/v1/projects/{a.e.project}/git"
    page = a.http.get(path, params={"limit": 1}, headers=a.headers()).json()
    low, high = sorted([later["operationId"], a.operation])
    assert page["nextCursor"] == page["items"][0]["operationId"] == low
    last = a.http.get(path, params={"limit": 1, "after": low}, headers=a.headers()).json()
    assert last["nextCursor"] is None and [i["operationId"] for i in last["items"]] == [high]
    assert a.http.get(path, params={"after": high}, headers=a.headers()).json() == {
        "items": [], "nextCursor": None}
    assert (release_state(a), result_state(a)) == before


def test_two_people_share_one_checkout_and_a_stale_save_is_refused(succeeded):
    a = succeeded
    people = ("requester", "carol")
    restores = [restore(a, person) for person in people]
    assert [r.status_code for _, r in restores] == [201, 201]
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda x: checkout(a, x[1][0], x[0]), zip(people, restores)))
    assert sorted(r.status_code for r in answers) == [201, 409], [r.text for r in answers]
    refused(next(r for r in answers if r.status_code == 409), "GRAPH-0003")
    checkout_id = next(r for r in answers if r.status_code == 201).json()["checkoutId"]
    assert count(a, "workspace_checkouts") == 1
    assert len(list(a.working.root.glob("generation-*"))) == 1
    assert [cursor(a, person)["checkoutId"] for person in people] == [checkout_id] * 2

    seen = view(a, checkout_id)
    assert view(a, checkout_id, "carol") == seen
    assert edit(a, checkout_id, seen, b"print('carol')\n", "carol").status_code == 200
    refused(edit(a, checkout_id, seen, b"print('stale')\n"), "GRAPH-0003")
    assert edit(a, checkout_id, view(a, checkout_id), b"print('both')\n").status_code == 200
    assert cursor(a)["checkoutId"] == checkout_id and view(a, checkout_id, "carol")["revision"] == 2
    # A voter without the request permission may look but not write.
    refused(edit(a, checkout_id, view(a, checkout_id, "alice"), b"x", "alice"), "AUTH-0030", 403)


def test_only_the_committed_output_of_the_last_attempt_opens(succeeded):
    a = succeeded
    # A valid stored checkpoint of the same attempt that is not what the Run succeeded with.
    other = published(a.e, a.storage, a.storage.restore(
        a.e.tenant, a.e.project, a.run["runId"], 1, a.step))
    with psycopg.connect(a.e.owner, row_factory=psycopg.rows.dict_row) as conn:
        content = checkpoint_content(conn.execute(
            "SELECT * FROM inv.storage_objects WHERE object_id=%s", (other,)).fetchone())
        conn.execute(
            "INSERT INTO inv.checkpoints(tenant_id,run_id,attempt,step_id,content_hash,checkpoint) "
            "VALUES(%s,%s,1,'earlier',%s,%s)",
            (a.e.tenant, a.run["runId"], checkpoint_digest(content), Jsonb(content)))
        conn.execute("INSERT INTO inv.checkpoint_objects VALUES(%s,%s,%s,1,'earlier',%s)",
                     (a.e.tenant, a.e.project, a.run["runId"], other))
    refused(restore(a, stepId="earlier")[1], "GRAPH-0003")
    refused(restore(a, stepId="missing")[1], "RES-0004", 404)
    refused(restore(a, sourceAttempt=2)[1], "GRAPH-0003")
    refused(restore(a, expectedVersion=a.run["version"] - 1)[1], "GRAPH-0003")
    refused(restore(a, "alice")[1], "AUTH-0030", 403)
    assert count(a, "workspace_restores") == 0


def test_changed_stored_bytes_are_refused_before_and_after_the_restore(succeeded):
    a = succeeded
    with psycopg.connect(a.e.owner) as conn:
        oid = conn.execute(
            "SELECT object_id FROM inv.checkpoint_objects WHERE tenant_id=%s AND run_id=%s AND step_id=%s",
            (a.e.tenant, a.run["runId"], a.step)).fetchone()[0]
    path = next(p for p in a.storage.provider.root.rglob(object_key(oid)))
    good = path.read_bytes()

    def store(raw):
        path.chmod(0o600)
        path.write_bytes(raw)
        path.chmod(0o400)

    store(good[:-1] + b" ")
    refused(restore(a)[1], "VERIFY-0010", 422)
    store(good)
    rid, restored = restore(a)
    assert restored.status_code == 201
    store(good[:-1] + b" ")
    refused(checkout(a, rid), "VERIFY-0010", 422)
    assert count(a, "workspace_checkouts") == 0 and cursor(a)["checkoutId"] is None
    store(good)
    assert checkout(a, rid).status_code == 201


@contextmanager
def forced(a, state):
    """Build a state the kernel itself never reaches; the row returns to what it was."""

    def become(value):
        with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.runs"):
            conn.execute("UPDATE inv.runs SET state=%s WHERE tenant_id=%s AND run_id=%s",
                         (value, a.e.tenant, a.run["runId"]))

    become(state)
    try:
        yield
    finally:
        become("succeeded")


@contextmanager
def leases_held(a):
    """The Node has not confirmed the release yet."""
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.resource_leases"):
        rows = conn.execute(
            "SELECT released_at,stop_receipt,tenant_id,lease_id FROM inv.resource_leases "
            "WHERE tenant_id=%s AND run_id=%s", (a.e.tenant, a.run["runId"])).fetchall()
        conn.execute("UPDATE inv.resource_leases SET released_at=NULL,stop_receipt=NULL "
                     "WHERE tenant_id=%s AND run_id=%s", (a.e.tenant, a.run["runId"]))
    assert rows
    try:
        yield
    finally:
        with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.resource_leases"):
            for row in rows:
                conn.execute("UPDATE inv.resource_leases SET released_at=%s,stop_receipt=%s "
                             "WHERE tenant_id=%s AND lease_id=%s", row)


@pytest.mark.parametrize("state", ["failed", "cancelled", "running", "verifying"])
def test_no_other_finished_or_active_state_opens_or_edits(succeeded, state):
    a = succeeded
    rid, restored = restore(a)
    assert restored.status_code == 201
    with forced(a, state):
        refused(restore(a)[1], "GRAPH-0003")
        refused(checkout(a, rid), "GRAPH-0003")
    checkout_id = checkout(a, rid).json()["checkoutId"]
    seen = view(a, checkout_id)
    with forced(a, state):
        refused(edit(a, checkout_id, seen, b"x"), "GRAPH-0003")
    assert view(a, checkout_id) == seen


def test_physical_release_grant_and_recovery_epoch_are_still_required(succeeded):
    a = succeeded
    rid, _ = restore(a)
    with leases_held(a):
        refused(restore(a)[1], "LEASE-0003")
        refused(checkout(a, rid), "LEASE-0003")
    checkout_id = checkout(a, rid).json()["checkoutId"]
    seen = view(a, checkout_id)
    with leases_held(a):
        refused(edit(a, checkout_id, seen, b"x"), "LEASE-0003")
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("DELETE FROM inv.project_grants WHERE tenant_id=%s AND subject_id=%s",
                     (a.e.tenant, a.jwt.subject("carol")))
    refused(edit(a, checkout_id, seen, b"x", "carol"), "AUTH-0030", 403)
    epoch = str(uuid4())
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("UPDATE inv.control_epoch SET epoch=%s WHERE singleton", (epoch,))
    a.e.db.recovery_epoch = epoch
    refused(edit(a, checkout_id, seen, b"x"), "STORE-0022", 404)
    refused(checkout(a, rid), "STORE-0022")
    assert cursor(a)["checkoutId"] is None


def test_an_edit_lock_stops_editing_after_success(succeeded):
    a = succeeded
    checkout_id = opened(a)
    seen = view(a, checkout_id)
    lock = (a.e.tenant, a.workspace_id)
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(
        conn, "public.workspace_edit_locks", "ALL"
    ):
        conn.execute(
            """INSERT INTO public.workspace_edit_locks(tenant_id,project_id,run_id,workspace_id,lock_id,
               checkout_id,held_by_subject_id,content_sha256,input_size_bytes,recovery_epoch,bound_run_version)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,1,%s,1)""",
            (a.e.tenant, a.e.project, a.run["runId"], a.workspace_id, uuid4(), checkout_id,
             a.jwt.subject("requester"), "0" * 64, a.e.epoch))
    try:
        refused(edit(a, checkout_id, seen, b"x"), "GRAPH-0003")
    finally:
        with psycopg.connect(a.e.owner) as conn, suspended_triggers(
            conn, "public.workspace_edit_locks", "ALL"
        ):
            conn.execute("DELETE FROM public.workspace_edit_locks WHERE tenant_id=%s AND workspace_id=%s", lock)
    assert edit(a, checkout_id, seen, b"print('ok')\n").status_code == 200
