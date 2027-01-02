"""Fresh hosted Linux only. Real single-document wait, synthetic identity provider."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import selectors
import ssl
import subprocess as sp
import sys
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes
import httpx
import pexpect
import psycopg

from node_offline_renewal import canonical
from node_transition_approval import TRUST, digest
from second_live import info, run, WRITERS
from settings_mounts import same, settings, volumes


def stopped(r, api, count):
    assert [info(name)["State"]["Running"] for name in WRITERS] == [api, False, False]
    with psycopg.connect(r.owner) as db:
        db.execute("SET TRANSACTION READ ONLY")
        row = db.execute("""SELECT kill_switch,
            (SELECT count(*) FROM inv.node_channels WHERE tenant_id=t.tenant_id AND enabled),
            (SELECT count(*) FROM inv.runs WHERE tenant_id=t.tenant_id),
            (SELECT count(*) FROM inv.resource_leases WHERE tenant_id=t.tenant_id AND released_at IS NULL),
            (SELECT count(*) FROM inv.execution_deliveries WHERE tenant_id=t.tenant_id AND phase IN ('queued','uncertain')),
            (SELECT count(*) FROM inv.execution_sessions WHERE tenant_id=t.tenant_id AND node_state<>'stopped')
            FROM inv.tenant_controls t WHERE tenant_id=%s""", (r.tenant,)).fetchone()
        assert row == (True, count, 0, 0, 0, 0), row


def ready(stream, timeout=120):
    deadline = time.monotonic() + timeout
    expected = b"PC5 public files, TLS and API ready\nGATEWAY_READY\n"
    with selectors.DefaultSelector() as poll:
        poll.register(stream, selectors.EVENT_READ)
        while expected:
            if not poll.select(max(0, deadline-time.monotonic())):
                raise RuntimeError("screen readiness timeout")
            chunk = os.read(stream.fileno(), len(expected))
            if not chunk or not expected.startswith(chunk):
                raise RuntimeError("screen readiness failed")
            expected = expected[len(chunk):]


@contextmanager
def gateway(linux):
    gate = "/usr/local/sbin/sv-screen"
    run(gate, "on", "1")
    try:
        with sp.Popen(["runuser", "-u", "runner", "--", "env", "RUNNER_ENVIRONMENT=github-hosted",
                       "/usr/bin/python3", "-u", "tests/loss_portal/open_trial.py", linux.svc.rev,
                       linux.r.jwt.issuer], stdin=sp.PIPE, stdout=sp.PIPE, text=True) as child:
            try:
                ready(child.stdout)
                origin = "https://127.0.0.1:18443"
                context = ssl.create_default_context(cafile="/tmp/trial-screen/ca.pem")
                with httpx.Client(base_url=origin, verify=context, trust_env=False,
                                  headers={"Origin": origin}, timeout=15) as client:
                    assert client.get("/readyz").json()["status"] == "ready"
                    print("NB199_LINUX_GATEWAY_OK", flush=True)
                    yield client
            finally:
                try:
                    child.communicate("close\n", timeout=20)
                except sp.TimeoutExpired:
                    child.terminate()
                    raise
            assert child.returncode == 0
    finally:
        run(gate, "off")


def request(api, r, method, route, code, data=None, claims=None):
    headers = {"Authorization": "Bearer " + r.jwt.token(claims=claims), "Idempotency-Key": str(uuid4())}
    response = api.request(method, "/v1/" + route, headers=headers, json=data)
    if response.status_code != code:
        raise RuntimeError("unexpected status", method, route.split("/")[-1], response.status_code)
    return response.json()


def isolate(api, r, removed):
    base = "nodes/" + removed + "/"
    facts = request(api, r, "GET", base+"quarantine-source", 200)
    assert facts.pop("nodeId") == removed and facts["mode"] == "quarantine-before-revoke"
    facts["stoppedInterval"] = "after-container-stop-without-floor"
    data = dict(expectedVersion=request(api, r, "GET", base+"control", 200)["version"],
                reasonCode="incident", quarantine=facts)
    path = "operations/containment-approvals"
    row = request(api, r, "POST", path, 201, dict(data, operation="quarantine", nodeId=removed))
    approval = row["approvalId"]
    decision = request(api, r, "POST", path+"/"+approval+"/decision", 200,
                       dict(contentDigest=row["contentDigest"], decision="protective"))
    assert decision["status"] == "approved"
    result = request(api, r, "POST", base+"quarantine", 202, dict(data, approvalId=approval))
    assert result["control"]["nodeStatus"] == "quarantined"
    assert result["quarantineReceipt"]["evidence"] == facts


class Window:
    """One real terminal of PC3, root. The blocks go in as their own text with a bracketed paste."""
    def __init__(self, linux, cycle):
        from field_term import Shell, text
        from pg_founding_handover import DATA, sha
        self.linux, self.text, self.sha, self.data = linux, text, sha, DATA
        self.shell = Shell("bash", "--norc", "--noprofile", "-i")
        self.put("T1", "APPROVED_SHA=", REPO=Path.cwd(), PYTHON_BIN=sys.executable, APPROVED_SHA=linux.svc.rev, PRIVATE=linux.r.tmp)
        self.put("P", "GUARD_P_OK")
        self.put("T2", "BUNDLE=", NORMAL=cycle.pilot.parents[1], STATE=linux.state, BUNDLE=cycle.bundle)

    def put(self, name, mark, *, answers=(), limit=180, may_fail=False, **values):
        code, out = self.shell.paste(self.text(name, **values), answers=answers, limit=limit)
        good = code == 0 and mark in out and "중단: " not in out
        if not good and not may_fail:
            print("BLOCK_FAILED NB-"+name, code, out.strip().splitlines()[-8:], flush=True)
            raise RuntimeError("pasted block failed", name, code)
        if good:
            print("BLOCK_OK NB-"+name, "pasted", flush=True)
        return (code, out) if may_fail else out

    def access(self, step):
        self.put("256", dict(open="INSTALL_DB_OPEN PGSERVICE=sv_install", close="INSTALL_DB_CLOSED")[step], STEP=step, OUT=self.data,
                 PIN=self.sha(self.data/"data-services.json"), LEDGER=self.linux.r.handover.role if step == "open" else "none", WHO="none")


def prepare(linux, cycle, removed, window):
    r = linux.r
    args = linux.svc.args
    out = window.put("42", "REVOKE_VOLUME_READY finalized 5", answers=[removed+" %N"], REVOKE_NODE=removed,
                     REVOKE_REASON="cessation-of-operation", API_VOLUME=args["API_VOLUME"], WORKER_VOLUME=args["WORKER_VOLUME"])
    assert re.search(r'"channel":\s*"revoked"', out)
    registry = linux.revocations
    assert registry.read_bytes()==b"[]\n" and str(registry)=="/etc/saintvision/revocations.json"
    window.put("41", "REG=/etc/saintvision/revocations.json", DIR=cycle.departure_commits)
    # The proposed NB-41: a folder without this renewal's receipts is refused with its reason, the right one is taken.
    _, out = window.put("41-proposed", "DEPARTURE_FOLDER_OK", may_fail=True, DIR=cycle.departure_commits.parent)
    assert re.search(r"중단: 이미 마감한 갱신인데 이 폴더에 전환 영수증 5개가 없습니다", out) and "DEPARTURE_FOLDER_OK" not in out, out[-600:]
    print("DEPARTURE_FOLDER_WRONG_REFUSED_OK", flush=True)
    window.put("41-proposed", "DEPARTURE_FOLDER_OK 마감한 갱신", DIR=cycle.departure_commits)
    out=window.put("247", "REVOCATIONS_ADDED", REVOKED_NODE=removed)
    raw=registry.read_bytes()
    assert f"REVOCATIONS_ADDED {removed} 2 {digest(raw)}" in out
    rows=json.loads(raw)
    assert len(rows)==2
    for name,row in zip(("previous-node-cert.pem", "node-cert.pem"),rows):
        cert=x509.load_pem_x509_certificate((cycle.bundle/"nodes"/removed/name).read_bytes())
        assert row["certificateSHA256"]==cert.fingerprint(hashes.SHA256()).hex()
        assert row["serialNumber"]==str(cert.serial_number) and row["reason"]=="cessation-of-operation"
    print("NB247_REVOCATIONS_ADDED_TWO_OK",flush=True)
    folder = cycle.departure_commits
    path = folder/"approval.json"
    assert not path.exists()
    window.access("open")
    window.put("41b", "STOPPED_NODE "+removed, GONE=removed)
    out = window.put("44", str(path), EXTRA=None, **{"--requester": r.person})
    window.access("close")
    raw = path.read_bytes()
    assert digest(raw)+"  "+str(path) in out and "이탈 노드: "+removed in out
    doc = json.loads(raw)
    assert doc["removedNodeId"] == removed and doc["quarantine"]["mode"] == "operator"
    assert {n["nodeId"] for n in doc["remaining"]} == set(linux.ids.values()) - {removed}
    out = window.put("44reg", "documentId", DBFILE=linux.dsn, **{"--confirm": digest(raw)})
    reg = json.loads(out[out.index("{"):out.rindex("}")+1])
    assert reg["sha256"] == digest(raw)
    return raw, reg


def approve(api, r, reg, raw):
    route = "operations/single-documents/" + reg["documentId"]
    assert request(api, r, "GET", route, 200)["document"].encode() == raw
    delay = (datetime.fromisoformat(reg["notBefore"]) - datetime.now(timezone.utc)).total_seconds()
    assert 0 < delay <= 601
    print("DEPARTURE_WAIT_REAL", flush=True)
    time.sleep(delay + 0.3)
    stopped(r, True, 4)
    nonce = request(api, r, "POST", route+"/challenge", 200, {})["nonce"]
    time.sleep(1.1)
    claims = dict(client_id="sv-approval", azp="sv-approval", auth_time=int(time.time()),
                  nonce=nonce, amr=["pwd", "otp"])
    vote = request(api, r, "POST", route+"/decision", 200,
                   dict(decision="approve", contentDigest=digest(raw), nonce=nonce), claims)
    assert vote["operatorDecision"]["decision"] == "approve"
    print("DEPARTURE_FRESH_APPROVAL_OK", flush=True)


@contextmanager
def approval_api(svc, *, expire=False):
    child = svc.block("219a", MINUTES=20 if expire else 25)
    try:
        try:
            child.expect(r"번호 (\d{4}): ")
            child.sendline(svc.rev+" "+child.match[1])
            child.expect_exact("API_ONLY_READY ")
        except (pexpect.EOF, pexpect.TIMEOUT):
            raise RuntimeError("approval API start failed") from None
        try:
            yield
        finally:
            if not expire:
                child.sendline("STOP")
            try:
                if expire:
                    child.expect_exact("정한 시간이 지났습니다", timeout=1300)
                    child.expect(pexpect.EOF, timeout=90)
                else:
                    child.expect_exact("API_ONLY_STOPPED", timeout=90)
                    child.expect(pexpect.EOF, timeout=30)
            except (pexpect.EOF, pexpect.TIMEOUT):
                raise RuntimeError("approval API stop failed") from None
            child.close()
            print("BLOCK_OK NB-219a", "time limit" if expire else "STOP", flush=True)
            assert not info(WRITERS[0])["State"]["Running"]
            if expire:
                assert child.exitstatus == 4
            else:
                assert child.exitstatus == 0
    finally:
        if not child.closed:
            child.close(force=True)
        assert "API_ONLY_STOPPED" in svc.block("219b")


def restart_during_install(linux, cycle):
    """API process outage, intact data services. Use the previous configuration unchanged."""
    assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    svc = linux.svc
    journal = json.loads((linux.state/"leaf-rotation-batch.json").read_bytes())
    batch_raw = (cycle.bundle/"batch.json").read_bytes()
    batch = json.loads(batch_raw)
    assert journal["batchDigest"] == digest(batch_raw) and journal["phase"] == "staging"
    assert journal["stagedNodeIds"] == [linux.ids["node1"]]
    cert = (linux.state/"control-cert.pem").read_bytes()
    assert x509.load_pem_x509_certificate(cert).fingerprint(hashes.SHA256()).hex() == batch["currentControlCertificateSHA256"]
    assert datetime.now(timezone.utc) < datetime.fromisoformat(batch["overlapExpiresAt"])
    kept = {n: volumes(n, info(n)) for n in WRITERS}
    assert all(info(n)["State"]["Running"] for n in WRITERS)
    run("docker", "stop", WRITERS[0])
    assert not info(WRITERS[0])["State"]["Running"]
    assert all(info(n)["State"]["Running"] for n in WRITERS[1:])
    run("docker", "stop", *WRITERS[1:])
    stopped(linux.r, False, 5)
    pointer = TRUST/"renewal-package"
    if not pointer.exists():
        linux.r.put(pointer, str(cycle.pilot.parents[1]).encode())
    assert pointer.read_text().strip() == str(cycle.pilot.parents[1])
    with approval_api(svc):
        stopped(linux.r, True, 5)
    stopped(linux.r, False, 5)
    print("STAGING_API_ONLY_CLOSED_OK", flush=True)
    assert "FOUNDED_SERVER_READY" in svc.block(155, GATE="closed", confirm=True)
    for n in WRITERS:
        spec = info(n)
        assert spec["State"]["Running"], (n, "not running")
        same(n, kept[n], spec)
        for path, mount in settings(n, spec).items():
            assert cert in [p.read_bytes() for p in Path(mount["Source"]).glob("*.pem")], (n, path, "another server certificate")
    print("STAGING_OLD_VOLUMES_KEPT", flush=True)
    with psycopg.connect(linux.r.owner, autocommit=True) as db:
        start = db.execute("SELECT clock_timestamp()").fetchone()[0]
        for _ in range(60):
            rows = svc.sample(db)
            if all(s=="online" and ts>start and v==(2 if node==linux.ids["node1"] else 1) and ok
                   for node,s,ts,v,ok,_ in rows):
                print("STAGING_OLD_VOLUME_FIVE_FRESH_OK", flush=True)
                return
            time.sleep(1)
    raise RuntimeError("mixed channel probes missing")


def after_close(linux, cycle):
    assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.geteuid() == 0 and os.getenv("INV_FOUNDING_REAL_WAIT") == "1"
    svc, r = linux.svc, linux.r
    svc.configure(1)
    removed = linux.ids["node5"]
    victim = "saintvision-" + removed.lower()
    assert info(victim)["State"]["Running"]
    run("docker", "stop", victim)
    assert not info(victim)["State"]["Running"]
    stopped(r, False, 5)
    start = time.monotonic()
    with approval_api(svc, expire=True):
        stopped(r, True, 5)
    assert 1198 < time.monotonic() - start < 1450
    stopped(r, False, 5)
    print("API_WINDOW_TIMEOUT_CLOSED", flush=True)
    window = Window(linux, cycle)
    with approval_api(svc):
        stopped(r, True, 5)
        with gateway(linux) as api:
            isolate(api, r, removed)
            raw, reg = prepare(linux, cycle, removed, window)
            stopped(r, True, 4)
            route = "operations/single-documents/" + reg["documentId"]
            assert request(api, r, "GET", route, 200)["document"].encode() == raw
            request(api, r, "POST", route+"/challenge", 409, {})
    stopped(r, False, 4)
    print("EARLY_APPROVAL_CLOSED", flush=True)
    with approval_api(svc):
        stopped(r, True, 4)
        with gateway(linux) as api:
            approve(api, r, reg, raw)
    stopped(r, False, 4)

    def closed():
        with psycopg.connect(r.owner) as db:
            return db.execute("""SELECT count(*) FROM inv.renewal_departures JOIN inv.renewal_departure_closures
                USING(tenant,epoch,authorization_id) WHERE tenant=%s AND epoch=%s AND removed_node=%s""",
                (r.tenant, r.epoch, removed)).fetchone()[0]

    window.access("open")
    out = window.put("45a", '"confirm"', EXTRA=None)
    confirm, = re.findall(r'"confirm":\s*"([0-9a-f]{64})"', out)
    assert confirm == digest(raw) and closed() == 0
    # The live NB-45b first. Its exact ending is printed, good or bad. A bad ending is never called a pass.
    code, out = window.put("45b", '"applied"', may_fail=True, EXTRA=None, **{"--confirm": confirm})
    print("NB45B_LIVE_TEXT exit", code, "applied", bool(re.search(r'"applied":\s*true', out)), "departure closed", closed(),
          "|", [line for line in out.splitlines() if line.startswith("중단")][-2:], flush=True)
    assert closed() == 1
    print("DEPARTURE_APPLIED_AND_CLOSED_OK", flush=True)
    if code != 0:
        out = window.put("45b-proposed", "DEPARTURE_CLOSED", EXTRA=None, **{"--confirm": confirm})
        assert re.search(r'"applied":\s*true', out) and closed() == 1
    window.access("close")
    window.shell.close()
    assert "FOUR_NODE_RESTART_READY" in svc.block("219c")
    stopped(r, False, 4)
    svc.excluded = {removed}
    svc.boot(2)
    assert not info(victim)["State"]["Running"]
    assert len(json.loads((svc.home/"api.json").read_bytes())["workspace"]["destinations"]) == 3
    with gateway(linux) as api:
        for slot in ("node1","node2","node3","node4"):
            item = request(api, r, "GET", "nodes/"+linux.ids[slot]+"/control", 200)
            assert item["nodeStatus"] == "online"
        assert request(api, r, "GET", "operations/kill-switch", 200)["killSwitchActive"]
    print("FOUR_AFTER_API_STOP_OK", flush=True)
    out = svc.block(302, GATE="closed", confirm=True, target="second")
    assert "DEPARTURE_PROVED active 4 closed 1" in out and "SERVERS_STOPPED" in out and not any(info(n)["State"]["Running"] for n in WRITERS)
    print("NB302_FOUR_NODES_STOPPED", flush=True)
