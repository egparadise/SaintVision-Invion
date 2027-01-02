"""Disposable hosted five-to-four trial with the installed access window, real SSH and PostgreSQL."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4
import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from inv.node_transport import NodeTLSClient
from five_fleet_regular_cycle import checked_json, publish_json, retain_control_certificate
from five_fleet_stop import provision_scope
import renewal_relay as relay
from node_transition_approval import digest, TRUST
from node_departure_receipt import canonical
import single_operator_db as auth

LAB = Path("/root/four")
ACCESS = Path("/opt/saintvision/access")
REMOVED = os.environ.get("INV_REMOVED", "node5")
assert REMOVED in relay.SLOTS
SLOTS = tuple(s for s in relay.SLOTS if s != REMOVED)
SITES = tuple(s for s in relay.SLOTS[:4] if s in SLOTS or s == "node3")
FIRST = SLOTS[0]



def pending_fixture(r, removed):
    from inv.ids import new_id
    import node_renewal_unknown as work
    other = str(uuid4())
    run, resource, project = new_id("run"), new_id("res"), new_id("prj")
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db, r.tenant)
        empty = work.snapshot(db, r.tenant, removed)
        db.execute("INSERT INTO inv.tenants VALUES (%s,'fixture')", (other,))
        for tenant in (other,r.tenant):
            auth.tenant_scope(db,tenant)
            db.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)",(tenant,project))
            db.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)",(tenant,project,run))
            for step in ("validated","planned"):
                db.execute("UPDATE inv.runs SET state=%s,version=version+1 WHERE tenant_id=%s AND run_id=%s",
                           (step,tenant,run))
        db.execute("INSERT INTO inv.resources VALUES(%s,%s,%s,'cpu',2,2)",(r.tenant,resource,removed))
        db.execute("""INSERT INTO inv.resource_leases(tenant_id,project_id,run_id,resource_id,lease_id,amount,expires_at,recovery_epoch)
            VALUES(%s,%s,%s,%s,%s,1,now()+interval '1 hour',%s)""",(r.tenant,project,run,resource,new_id("lse"),r.epoch))
        full = work.snapshot(db,r.tenant,removed)
        assert full != empty
        with db.transaction(force_rollback=True):
            db.execute("""INSERT INTO inv.resource_leases(tenant_id,project_id,run_id,resource_id,lease_id,amount,expires_at,recovery_epoch)
                VALUES(%s,%s,%s,%s,%s,1,now()+interval '1 hour',%s)""",(r.tenant,project,run,resource,new_id("lse"),uuid4()))
            try:
                work.snapshot(db,r.tenant,removed)
            except ValueError:
                pass
            else:
                raise AssertionError("mixed generation was accepted")
        r.mark("FOUR_MIXED_GENERATION_REFUSED")
        with db.transaction(force_rollback=True):
            work.close_work(db,r.tenant,removed,full)
            assert db.execute("SELECT state FROM inv.runs WHERE tenant_id=%s AND run_id=%s",(r.tenant,run)).fetchone()==("failed",)
        assert work.snapshot(db,r.tenant,removed)==full
    return other,run


def check_wrong_targets(r,cycle,removed):
    import node_departure_session as gate
    state = json.loads((cycle.state/"private-state.json").read_bytes())
    for key in ("tenantId","epoch","operation"):
        with psycopg.connect(state["adminDSN"]) as conn:
            try:
                gate.source(conn,dict(state,**{key:str(uuid4())}))
            except ValueError:
                continue
            raise AssertionError("incorrect namespace accepted")
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"]) as conn:
        try:
            gate.source(conn,state)
        except (ValueError,psycopg.errors.UndefinedTable):
            pass
        else:
            raise AssertionError("incorrect DB accepted")
    r.mark("FOUR_WRONG_DATABASE_TENANT_EPOCH_REFUSED")


def depart(linux, cycle):
    r = linux.r
    removed = linux.ids[REMOVED]
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    sp.run(["docker", "stop", linux.live[REMOVED][0]], check=True, capture_output=True)
    assert cycle.cp("revoke-node-certificate", "--node-id", removed, "--reason", "cessation-of-operation")["channel"] == "revoked"
    # Model the automatic containment signal. All departure decisions and closure use the product.
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db, r.tenant)
        assert db.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
                          (r.tenant, removed)).rowcount == 1
    registry = r.tmp/"revoked"
    rows = []
    for name in ("previous-node-cert.pem", "node-cert.pem"):
        cert = x509.load_pem_x509_certificate((cycle.bundle/"nodes"/removed/name).read_bytes())
        rows.append(dict(certificateSHA256=cert.fingerprint(hashes.SHA256()).hex(),
                         serialNumber=str(cert.serial_number), reason="cessation-of-operation",
                         revokedAt=datetime.now(timezone.utc).isoformat()))
    r.put(registry, canonical(rows))
    folder = cycle.output/"commits"
    args = ["authorize-renewal-departure", "--bundle", cycle.bundle, "--departure", folder, "--revocations", registry]
    login = r.tmp/"one-off"
    access = psycopg.conninfo.conninfo_to_dict(r.owner)
    r.put(login, (access["user"]+"\n"+access["password"]+"\n").encode())
    login.chmod(0o600)
    args.extend(["--installation-login", login, "--stopped-node", removed])
    check_wrong_targets(r,cycle,removed)
    pending = pending_fixture(r,removed) if os.getenv("INV_PENDING")=="1" else None
    doc = cycle.cp(*args, "--inspect", "--requester", r.person, "--automatic-cause", "hosted-failure")
    raw = canonical(doc)
    assert doc["removedNodeId"] == removed and len(doc["remaining"]) == 4
    r.put(folder/"approval.json", raw)
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db, r.tenant)
        req, = db.execute("SELECT request_id FROM inv.register_single_document(%s,%s,%s,%s)",
                          (r.tenant, "node-departure", doc["authorization"], raw)).fetchone()
        db.commit()
        auth.tenant_scope(db, r.tenant)
        delay, remaining = db.execute("SELECT extract(epoch FROM not_before-created_at),extract(epoch FROM not_before-clock_timestamp()) FROM inv.single_requests WHERE tenant_id=%s AND request_id=%s",(r.tenant,req)).fetchone()
        assert delay == 600 and 0 < remaining <= 600
        print("FOUR_APPROVAL_DELAY",int(delay),float(remaining),flush=True)
        db.commit()
        r.mark("FOUR_DEPARTURE_WAIT_START")
        time.sleep(float(remaining)+0.3)
        db.commit()
        auth.approve_single(db, r.tenant, req)
    plan = cycle.cp(*args, "--check")
    assert plan["confirm"] == digest(raw)
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db,r.tenant)
        assert db.execute("SELECT count(*) FROM inv.renewal_departures WHERE tenant=%s",(r.tenant,)).fetchone()==(0,)
        assert db.execute("SELECT count(*) FROM inv.single_use_proof(%s,'document',%s)",
                          (r.tenant,"node-departure/"+doc["authorization"])).fetchone()==(0,)
    assert cycle.cp(*args, "--apply", "--confirm", plan["confirm"])["applied"]
    # Re-open both transactions with the same signed document. Nothing may be consumed twice.
    assert cycle.cp(*args, "--apply", "--confirm", plan["confirm"])["applied"]
    login.unlink()
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db, r.tenant)
        assert db.execute("""SELECT count(*) FROM inv.renewal_departures JOIN inv.renewal_departure_closures
          USING(tenant,epoch,authorization_id) WHERE tenant=%s AND epoch=%s AND removed_node=%s""",
                          (r.tenant, r.epoch, removed)).fetchone() == (1,)
        if pending:
            other,run = pending
            assert db.execute("SELECT state FROM inv.runs WHERE tenant_id=%s AND run_id=%s",(other,run)).fetchone()==("planned",)
            state, = db.execute("SELECT state FROM inv.runs WHERE tenant_id=%s AND run_id=%s",(r.tenant,run)).fetchone()
            print("FOUR_PENDING_STATE",state,flush=True)
            # The live worker reconciles an unclaimed lease under the active kill switch.
            # Require durable evidence, not just a terminal state.
            assert state=="cancelled"
            assert db.execute("""SELECT count(*) FROM inv.outbox WHERE tenant_id=%s AND run_id=%s
                AND event_type='inv.containment.run_cancelled' AND payload->>'reason'='kill_switch'
                AND payload->'reclaimedUnclaimed'='true'::jsonb""",(r.tenant,run)).fetchone()==(1,)
            assert db.execute("""SELECT count(*) FROM inv.resource_leases l
                JOIN inv.reservation_aborts a ON (a.tenant_id,a.run_id,a.abort_id)=(l.tenant_id,l.run_id,l.reservation_abort)
                WHERE l.tenant_id=%s AND l.run_id=%s AND l.released_at IS NOT NULL
                  AND a.reason='cancelled_before_claim' AND a.recovery_epoch=%s""",(r.tenant,run,r.epoch)).fetchone()==(1,)
            assert db.execute("SELECT count(*) FROM inv.evidence WHERE tenant_id=%s AND run_id=%s",(other,run)).fetchone()==(0,)
            r.mark("FOUR_PENDING_CLOSED_OTHER_TENANT_INTACT_ROLLBACK_OK")
    r.mark("FOUR_DEPARTURE_CLOSED synthetic quarantine and real departure wait")


def wait_for(path, proc, timeout=90):
    end = time.monotonic()+timeout
    while not path.exists():
        assert proc.poll() is None and time.monotonic() < end, "fixture process did not publish"
        time.sleep(.1)


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)
