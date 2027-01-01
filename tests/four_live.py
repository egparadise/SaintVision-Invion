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
        auth.pass_wait(db, r.tenant, req)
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
            assert db.execute("SELECT state FROM inv.runs WHERE tenant_id=%s AND run_id=%s",(r.tenant,run)).fetchone()==("failed",)
            assert db.execute("SELECT count(*) FROM inv.evidence WHERE tenant_id=%s AND run_id=%s",(other,run)).fetchone()==(0,)
            r.mark("FOUR_PENDING_CLOSED_OTHER_TENANT_INTACT_ROLLBACK_OK")
    r.mark("FOUR_DEPARTURE_CLOSED synthetic quarantine and shortened departure wait")


def wait_for(path, proc, timeout=90):
    end = time.monotonic()+timeout
    while not path.exists():
        assert proc.poll() is None and time.monotonic() < end, "fixture process did not publish"
        time.sleep(.1)


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)


def plans(linux, cycle, batch):
    r = linux.r
    for name in ("bootstrap.pub", "bootstrap.spki-sha256"):
        shutil.copyfile(TRUST/"issuance"/name, ACCESS/name)
    shutil.copyfile(cycle.state/"ca.pem", ACCESS/"ca.pem")
    (ACCESS/"scope.json").write_bytes(canonical(dict(tenant=r.tenant, epoch=r.epoch, nodes=linux.ids)))
    for name in ("bootstrap.pub", "bootstrap.spki-sha256", "ca.pem", "scope.json"):
        (ACCESS/name).chmod(0o644)
    write(TRUST/"renewal-package", str(cycle.pilot.parents[1]).encode())
    exchange = TRUST/"issuance/exchange"/str(uuid4())
    for name in ("request.json", "approval.json", "response.json"):
        write(exchange/name, (cycle.output/name).read_bytes())
    for slot in SITES:
        dest = home(slot, batch)/"approval"
        for name in ("request.json", "response.json", "approval.json"):
            write(dest/("confirmation.json" if name=="approval.json" else name), (exchange/name).read_bytes())
        write(dest/"batch.json", (cycle.bundle/"batch.json").read_bytes())
    for slot in SLOTS:
        node = linux.ids[slot]
        bundle = cycle.bundle/"nodes"/node
        for action in ("install", "finalize"):
            worker = dict(node=node, worker=str(cycle.worker), bundle=str(bundle))
            worker.update({"worker-root":str(cycle.workers[node]), "renewal-batch":str(cycle.bundle/"batch.json"),
                           "fleet-check":str(cycle.output/"checks"/(node+".json")),
                           "commit-receipt":str(cycle.output/"commits"/(node+".json"))})
            cp = dict(tenant=r.tenant, epoch=r.epoch, node=node, proposal=str(bundle/"rotation.json"))
            cp.update({"control-key":str(cycle.state/"control-key.pem"),"control-cert":str(cycle.state/"control-cert.pem"),
                       "ca":str(cycle.state/"ca.pem"), "dsn-file":str(cycle.output/(node+"-"+action+".dsn")),
                       "node-cert":str(bundle/("previous-node-cert.pem" if action=="install" else "node-cert.pem"))})
            for machine, role, plan in [(slot, "worker", worker), ("node3","issue",cp)]:
                if machine == "node5":
                    continue
                write(home(machine,batch)/action/slot/role/"plan.json", canonical(plan))


def home(slot, batch):
    if slot == "node5":
        from pc5_manager import BASE
        return Path(BASE)/"etc/renewal-relay"/batch
    return LAB/slot/"settings/renewal-relay"/batch


def start(slot, port):
    log = (LAB/(slot+".log")).open("ab")
    proc = sp.Popen(["unshare", "--mount", "--propagation", "private", "bash", "tests/four_live_setup.sh",
                     slot, str(port)], stdout=log, stderr=log)
    folder = LAB/slot
    wait_for(folder/"sshd.pid", proc, 30)
    write(folder/"known", slot.encode()+b" "+(folder/"host.pub").read_bytes())
    return proc, dict(host="127.0.0.1", user="sv-relay", alias=slot, port=port,
                      identity=str(LAB/"client"), knownHosts=str(folder/"known"))


def open_window(proc, batch, reject=False):
    result = sp.run(["nsenter", "-t", str(proc.pid), "-m", "sudo", "-u", "trial-owner", "-H",
                     "bash", ACCESS/"sv-access.sh", "open", batch], capture_output=True)
    if not reject and result.returncode:
        print("open refusal class", result.stderr.split(b"refused: approval:")[-1][:48]
              if b"refused: approval:" in result.stderr else result.returncode, flush=True)
    assert (result.returncode != 0) == reject



def journey(linux, cycle, request):
    r = linux.r
    batch = digest((cycle.bundle/"batch.json").read_bytes())
    plans(linux,cycle,batch)
    procs, hosts = {}, {}
    for i, slot in enumerate(SITES):
        procs[slot], hosts[slot] = start(slot, 24201+i)
    if REMOVED not in SITES:
        hosts[REMOVED] = dict(hosts[FIRST],port=24999)
    cfg = dict(nodes=linux.ids, hosts=hosts, generation=1, **linux.manager_cfg)
    r.mark("FOUR_REMOVED_SLOT "+REMOVED)
    config = Path("/etc/saintvision/relay.json")
    write(config, canonical(cfg))
    bad = home(FIRST, batch)/"approval/confirmation.json"
    original = bad.read_bytes()
    write(bad, (r.tmp/"output-five-renew/approval.json").read_bytes())
    open_window(procs[FIRST], batch, True)
    write(bad, original)
    for proc in procs.values():
        open_window(proc,batch)
    r.mark("FOUR_ACCESS_OPEN wrong confirmation rejected")
    archive, = (cycle.state/"leaf-rotation-finalized").glob("*.departure.json")
    absent = archive.with_suffix(".missing")
    archive.rename(absent)
    try:
        refusal = sp.run([*relay.ssh(hosts["node3"]), "roster",batch,"install"],capture_output=True)
        assert refusal.returncode==1 and b"refused" in refusal.stderr
    finally:
        absent.rename(archive)
    assert relay.approved_slots(cfg,batch,"install") == SLOTS
    r.mark("FOUR_ARCHIVE_MISSING_REFUSED_THEN_RESTORED")
    cp = relay.ssh(hosts["node3"])
    denied = sp.run([*cp,"begin",REMOVED,batch,"install",linux.ids[REMOVED]], capture_output=True)
    assert denied.returncode == 64 and not (home("node3",batch)/"install"/REMOVED).exists()
    r.mark("FOUR_REMOVED_WRITE_REFUSED")
    inbox = config.parent/"renewal-node5"/batch
    def pc5(step, *extra):
        sp.run([sys.executable, "tools/pc5_manager.py", "renew", step, batch, *extra], check=True, timeout=60)
    if "node5" in SLOTS:
        source = inbox/"inspect-install"
        write(source/"batch.json", (cycle.bundle/"batch.json").read_bytes())
        for item in (cycle.bundle/"nodes"/linux.ids["node5"]).iterdir():
            write(source/item.name,item.read_bytes())
        pc5("inspect-install","--nonce",os.urandom(32).hex())
    cycle.preflight()
    for action in ("install","finalize"):
        client = NodeTLSClient(ca_file=cycle.state/"ca.pem",certificate_file=cycle.state/"control-cert.pem",
                               key_file=cycle.state/"control-key.pem")
        def launch():
            return sp.Popen([sys.executable, relay.__file__, action, batch], stdin=sp.DEVNULL)
        for i, slot in enumerate(SLOTS):
            node = linux.ids[slot]
            authz = provision_scope(cycle, request, node, action)
            scope = (cycle.output/(node+"-"+action+"-scope.json")).read_bytes()
            write(cycle.output/(node+"-"+action+".dsn"), authz.db._dsn.encode())
            work = home(slot,batch)/action/slot/"worker"
            if slot != "node5":
                write(work/"scope.json", scope)
            write(home("node3",batch)/action/slot/"issue/scope.json", scope)
            if action == "install":
                cycle.install_check(node)
            if slot == "node5":
                write(inbox/action/"scope.json",scope)
                name, folder = ("fleet-check","checks") if action=="install" else ("commit-receipt","commits")
                write(inbox/action/(name+".json"),(cycle.output/folder/(node+".json")).read_bytes())
                pc5(action)
            issue = home("node3", batch)/action/slot/"issue/scope.json"
            assert (work/"scope.json").read_bytes()==issue.read_bytes()==scope
            if i == 1:
                write(issue, (home("node3",batch)/action/FIRST/"issue/scope.json").read_bytes())
                wrong = sp.run([*cp,"begin",slot,batch,action,node],capture_output=True)
                assert wrong.returncode==1 and b"refused" in wrong.stderr and not (work/"completed").exists()
                write(issue,scope)
                r.mark("FOUR_WRONG_SCOPE_REFUSED "+action)
            if i == 0:
                if action == "install":
                    # An active but unreachable SSH service must not be treated as departed.
                    procs[slot].terminate()
                    procs[slot].wait(timeout=10)
                    assert launch().wait(timeout=140)==1
                    assert authz.status()["phase"]=="restarting"
                    assert not (work/"completed").exists()
                    assert not (home("node3", batch)/action/SLOTS[1]/"issue/lock").exists()
                    r.mark("FOUR_ACTIVE_UNREACHABLE_STOPPED")
                    # Bring up the same slot with its original identity and mounts.
                    procs[slot], same = start(slot,hosts[slot]["port"])
                    assert hosts[slot] == same
                proc = launch()
            else:
                proc.send_signal(signal.SIGCONT)
            wait_for(work/"completed", proc, 180)
            if action=="finalize" and i==0:
                proc.terminate()
                proc.wait(timeout=10)
                completed = (work/"completed").stat().st_mtime_ns
                proc = launch()
                r.mark("FOUR_FINALIZE_DISCONNECTED")
            receipt = work/(work/"delivering").read_text()/"receipt"
            if slot=="node5":
                pc5("export-"+action)
                receipt = inbox/"results"/(action+".json")
            bundle = cycle.bundle/"nodes"/node
            if action=="install":
                installed=cycle.output/"installed"/(node+".json")
                publish_json(installed,json.loads(receipt.read_bytes()))
                cycle.cp("stage-leaf-rotation-batch","--bundle",cycle.bundle,"--node-receipt",installed)
            def observe(nonce):
                return checked_json(cycle.worker,"observe-floor","--worker-root",cycle.workers[node],"--nonce",nonce)
            time.sleep(21)
            if i+1 < len(SLOTS):
                proc.send_signal(signal.SIGSTOP)
            assert authz.verify(observe,(bundle/"node-cert.pem").read_bytes(),client)=="verified"
            if action=="finalize" and i==0:
                assert completed == (work/"completed").stat().st_mtime_ns
            r.mark("FOUR_VERIFIED "+slot+" "+action)
        assert proc.wait(timeout=45)==0
        if action=="install":
            installed = time.time()
            expires = datetime.fromisoformat(json.loads((cycle.output/"request.json").read_bytes())["request"]["expires"]).timestamp()
            end = datetime.fromisoformat(json.loads((cycle.bundle/"batch.json").read_bytes())["overlapExpiresAt"]).timestamp()
            assert installed < expires < end
            retain_control_certificate(cycle.state,r.tmp/"retired-control")
            cycle.cp("commit-leaf-rotation-batch","--bundle",cycle.bundle,"--output",cycle.output/"commits")
            for server in procs.values():
                sp.run(["nsenter","-t",str(server.pid),"-m","bash",ACCESS/"sv-access.sh","pause",batch],
                       capture_output=True,check=True)
            time.sleep(max(0,expires-time.time()+1))
            for server in procs.values():
                open_window(server,batch)
            reopened = time.time()
            assert expires < reopened < end
            print("FOUR_CLOCK",int(installed),int(expires),int(reopened),int(end),flush=True)
            late = sp.run([*relay.ssh(hosts[FIRST]),"worker",FIRST,batch,"install",linux.ids[FIRST]],
                          capture_output=True)
            assert late.returncode==64 and b"approval expired" in late.stderr
            r.mark("FOUR_LATE_INSTALL_REFUSED")
    for slot in SITES:
        res=sp.run([*relay.ssh(hosts[slot])[:-3], "sv-finish",batch], capture_output=True,check=True)
        assert res.stdout.strip()==b"archived"
        open_window(procs[slot], batch, True)
        refused = sp.run([*relay.ssh(hosts[slot]), "worker", slot, batch, "finalize", linux.ids[slot]],
                         capture_output=True)
        assert refused.returncode==64 and b"closed" in refused.stderr
        assert sp.run([*relay.ssh(hosts[slot])[:-3], "sv-finish",batch], capture_output=True,
                      check=True).stdout.strip()==b"archived"
        r.mark("FOUR_FINISHED_REOPEN_AND_WRITE_REFUSED "+slot)
        procs[slot].terminate()
        procs[slot].wait(timeout=10)
    flags=[]
    for node, root in cycle.workers.items():
        path=cycle.output/"settled"/(node+".json")
        publish_json(path,checked_json(cycle.worker,"attest-finalized","--worker-root",root,"--bundle",cycle.bundle/"nodes"/node))
        flags.extend(["--finalized-receipt",path])
    cycle.cp("retire-leaf-rotation-batch","--bundle",cycle.bundle,*flags)
    with psycopg.connect(r.owner) as db:
        rows=db.execute("""SELECT channel_version,count(DISTINCT node_id) FROM sv_transition.closed_node_steps
                        WHERE operation=%s GROUP BY 1 ORDER BY 1""",(linux.operation,)).fetchall()
        assert rows==[(1,5),(2,5),(3,4)]
    r.mark("FOUR_RELAY_RETIRED")
