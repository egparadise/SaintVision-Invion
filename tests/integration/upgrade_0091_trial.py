"""Disposable GitHub-only 0074 -> 0091 rehearsal. No production credentials."""
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from inv import observer_release
from inv.ids import new_id
import pki_support as pki
import rehearse_lan_upgrade as lan
from test_renewal_departure_install import migrate
from tests.test_single_founding_issuance import boot, f
import tests.test_single_founding_issuance as first
import test_approval_mode_command as mode
import single_operator_db as single
import approval_mode
import node_issuance_authority as issuance
import check_transition_definer_profile as profile

OLD = "0074_device_withdrawal"
NEW = "0091_single_operator_approval"
RESULT = {}
pytestmark = pytest.mark.postgres


@contextmanager
def stage(label):
    start = monotonic()
    try:
        yield
    except BaseException:
        RESULT["failed"] = label
        raise
    finally:
        RESULT.setdefault("seconds", {})[label] = round(monotonic()-start, 3)
        (Path(os.environ["RUNNER_TEMP"]) / "timing.json").write_text(json.dumps(RESULT)+"\n")


def seed(db, fleet, work, monkeypatch):
    tenant, epoch = fleet.tenant, fleet.grant["epoch"]
    project = new_id("prj")
    nodes = [dict(nodeId=new_id("nod"), nodeIP=f"192.0.2.{n}", nodePort=8443) for n in range(11, 14)]
    # Use real keys and certificates. Only the synthetic issuer's clock is in the past.
    class Past(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz)-timedelta(days=49)
    with monkeypatch.context() as mp:
        mp.setattr(pki, "datetime", Past)
        ca = pki.authority()
        control = pki.issue(ca, f"spiffe://saintvision.ai/tenant/{tenant}/control-plane/epoch/{epoch}")
        for item in nodes:
            item["peer"] = pki.issue(ca, f"spiffe://saintvision.ai/tenant/{tenant}/node/{item['nodeId']}/epoch/{epoch}",
                                     server=True, address=item["nodeIP"])
    for cert in [ca.cert, control.cert, *(node["peer"].cert for node in nodes)]:
        cert.verify_directly_issued_by(ca.cert)
        assert cert.not_valid_after_utc < datetime.now(timezone.utc)
    with psycopg.connect(db.owner) as c:
        assert c.execute("SELECT to_regnamespace('sv_transition')").fetchone() == (None,)
        c.execute("INSERT INTO inv.control_epoch VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
        c.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic')", (tenant,))
        c.execute("INSERT INTO inv.projects VALUES(%s,%s)", (tenant, project))
        c.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,'operator',true)",(tenant,project))
        for item in nodes:
            peer = item.pop("peer")
            node = item["nodeId"]
            then = peer.cert.not_valid_before_utc + timedelta(minutes=5)
            c.execute("""INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds,heartbeat_at,probe_started_at)
                         VALUES(%s,%s,'offline',%s,0,%s,%s)""",(tenant,node,epoch,then,then))
            c.execute("INSERT INTO inv.node_probes VALUES(%s,%s,%s,%s,%s)", (tenant,node,single.nonce_hash(),then,then))
            c.execute("""INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,
                         certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,%s,%s,%s,true)""",
                      (tenant,node,epoch,"https://"+item["nodeIP"]+":8443",peer.fingerprint,peer.cert.not_valid_after_utc))
            c.execute("INSERT INTO inv.node_channel_audit VALUES(%s,%s,1,'provision',%s,%s)",(tenant,node,peer.fingerprint,then))
        for _ in range(4):
            run = new_id("run")
            c.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)",(tenant,project,run))
        for state in ("validated", "planned", "awaiting_approval"):
            c.execute("UPDATE inv.runs SET state=%s,version=version+1 WHERE tenant_id=%s AND run_id=%s",
                      (state,tenant,run))
        expires = datetime.now(timezone.utc)+timedelta(days=1 if os.environ["PENDING"]=="live" else -47)
        c.execute("""INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,
                     action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,
                     expires_at,created_at) VALUES(%s,%s,%s,%s,'operator',%s,%s,'v1',%s,4,2,%s,%s)""",
                  (tenant,project,run,new_id("apr"),single.nonce_hash(),str(uuid4()),epoch,expires,expires-timedelta(days=2)))
        assert c.execute("SELECT kill_switch FROM inv.tenant_controls").fetchone()==(False,)
    lan_state = dict(adminDSN=db.owner, runtimeDSN=db.runtime, container=os.environ["TRIAL_CONTAINER"],
                     tenantId=tenant, epoch=epoch, nodes=nodes)
    (work/"private-state.json").write_text(json.dumps(lan_state))
    return ca, control


def check_observer(fleet, ca, cp):
    root = observer_release.ROOT
    for name, data in {"ca.pem":ca.pem,"key.pem":cp.private,"client.pem":cp.pem,
                       "observer.json":json.dumps({"tenantId":fleet.tenant}).encode()}.items():
        (root/name).write_bytes(data)
        (root/name).chmod(0o600)
    assert observer_release.client()[0] == fleet.tenant
    return observer_release.credentials(SimpleNamespace(recovery_epoch=fleet.grant["epoch"]))


def counts(db):
    with psycopg.connect(db.owner) as c:
        assert dict(c.execute("SELECT state,count(*) FROM inv.runs GROUP BY state").fetchall())=={"draft":3,"awaiting_approval":1}
        assert c.execute("SELECT status,required_approvals FROM inv.approval_requests").fetchall()==[("pending",2)]
        assert c.execute("""SELECT count(*) FROM inv.nodes n JOIN inv.node_channels h USING(tenant_id,node_id)
            WHERE n.status='offline' AND n.heartbeat_at<now()-interval '40 days' AND h.certificate_not_after<now()""").fetchone()==(3,)
        assert c.execute("SELECT count(*) FROM inv.run_attempts").fetchone()==(0,)
        assert c.execute("SELECT count(*) FROM inv.resource_leases").fetchone()==(0,)
        assert c.execute("SELECT count(*) FROM inv.execution_deliveries").fetchone()==(0,)
        return c.execute("SELECT version_num FROM public.alembic_version").fetchone()[0]

def install(db, fleet):
    role = "trial_" + uuid4().hex
    with psycopg.connect(db.owner) as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(role)))
        c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(sql.Identifier(db.database_name),sql.Identifier(role)))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA inv TO {}").format(sql.Identifier(role)))
    pg = {"PG"+("DATABASE" if k=="dbname" else k.upper()):v for k,v in conninfo_to_dict(db.owner).items()}
    result = subprocess.run([sys.executable, "tools/install_transition_guards.py", "install", "--ledger-owner",role],
                            env={**os.environ,**pg},capture_output=True)
    if result.returncode:
        raise RuntimeError("guard install refused: "+result.stderr.decode().splitlines()[-1][:140])
    assert not any(row["problems"] for row in profile.audit(db.owner, operator=role))
    with psycopg.connect(db.owner) as c:
        assert not c.execute("SELECT has_database_privilege(%s,current_database(),'CREATE')",(role,)).fetchone()[0]
        assert c.execute("SELECT to_regclass('sv_transition.fleet_foundings') IS NOT NULL").fetchone()[0]
        user = new_id("usr")
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'synthetic')",
                  (fleet.tenant,"t"+fleet.tenant[:8]))
        c.execute("""INSERT INTO public.users(user_id,tenant_id,external_subject,email,display_name,status)
                     VALUES(%s,%s,%s,%s,'synthetic','active')""",(user,fleet.tenant,mode.OPERATOR,user+"@example.invalid"))
        c.execute("INSERT INTO inv.business_subjects(tenant_id,subject_id,user_id) VALUES(%s,%s,%s)",(fleet.tenant,mode.OPERATOR,user))
        c.execute("""INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve)
                     VALUES(%s,%s,%s,true,true,true)""",(fleet.tenant,mode.OPERATOR,uuid4()))
        return user


def continuation(db, fleet, work, user, capsys, monkeypatch, backup_hash):
    # Separate diagnostic only: the field chain has already stopped on expired TLS.
    # Use the project's signed bootstrap/witness fixture and synthetic login claims.
    with psycopg.connect(db.owner) as c:
        cluster, name = c.execute("SELECT system_identifier::text,current_database() FROM pg_control_system()").fetchone()
    fleet.grant.update(systemIdentifier=cluster,database=name,backupSha256=backup_hash)
    first.seed(fleet)
    first.start(fleet)
    leaf = first.issue(fleet, first.initial(fleet), initial=True)
    fleet.history([first.leaf.fingerprint(x509.load_pem_x509_certificates(leaf)[0])])
    first.deliver(fleet)
    monkeypatch.setenv("INV_PROVISION_DSN",db.owner)
    monkeypatch.setattr(approval_mode,"TRUST",fleet.server)
    owner = first.new_key()
    mode.install(fleet.server/"approval-mode","owner",owner)
    assert mode.call(capsys,"close-bootstrap","--tenant",fleet.tenant)[0]==0
    with psycopg.connect(db.owner) as c:
        measurement,_=single.measure_login(c,fleet.tenant,mode.OPERATOR)
    m=SimpleNamespace(t=fleet.tenant,user=user,measurement=str(measurement),product=fleet.product,path=work)
    doc=mode.prepare(m,capsys)
    sig=work/"owner.sig"
    # Simulate the offline key prompt, retaining real PKCS8 decryption and signing.
    password=uuid4().hex
    key=work/"locked.pem"
    key.write_bytes(owner.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                        serialization.BestAvailableEncryption(password.encode())))
    key.chmod(0o600)
    with monkeypatch.context() as mp:
        mp.setattr(sys,"stdin",SimpleNamespace(isatty=lambda:True))
        mp.setattr("getpass.getpass",lambda prompt:password)
        assert mode.call(capsys,"sign-enable","--document",doc,"--key",key,"--out",sig)[0]==0
    code,out=mode.call(capsys,*mode.enabling(m,doc,sig))
    if os.environ["PENDING"]=="live":
        assert (code,out)==(2,{"refused":"unused approvals are still open"})
        RESULT["diagnostic"]="mode refused with unexpired pending approval"
        assert mode.call(capsys,"status","--tenant",m.t)[1]["mode"]=="independent-two"
    else:
        assert code==0 and out["mode"]=="single-operator",out
        assert mode.call(capsys,"close-admission","--tenant",m.t,"--reason","synthetic maintenance")[0]==0
        assert mode.call(capsys,"status","--tenant",m.t)[1]["mode"]=="single-operator"
        RESULT["diagnostic"]="single operator enabled and admission closed"


def rollback(db, directory, pin, baseline):
    # Hold the upgraded database under another name, restore the original name
    # from the verified bytes and check every pre-existing column and row.
    manifest = json.loads((directory/"manifest.json").read_bytes())
    assert manifest["archiveSha256"]==pin
    archive=lan.read_snapshot(directory,manifest)
    held="held_"+uuid4().hex
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"],autocommit=True) as c:
        ident=sql.Identifier(db.database_name)
        c.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(ident,sql.Identifier(held)))
        try:
            c.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(ident))
            inside=make_conninfo(db.owner,host="127.0.0.1",port=5432)
            result=lan.Postgres(os.environ["TRIAL_CONTAINER"]).run("pg_restore",["--dbname",inside,"--exit-on-error"],stdin=archive)
            assert result.returncode==0
            assert lan.digest_db(db.owner)==baseline
            assert counts(db)==OLD
            with psycopg.connect(db.owner) as restored:
                tenant,epoch=restored.execute("SELECT tenant_id,recovery_epoch FROM inv.nodes LIMIT 1").fetchone()
            with lan.runtime(dict(runtimeDSN=db.runtime,epoch=str(epoch))).transaction(str(tenant)) as runtime:
                assert len(runtime.execute("SELECT node_id FROM inv.nodes").fetchall())==3
            RESULT["rollback"]="0074 exact inventory"
        finally:
            c.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(held)))


@pytest.mark.parametrize("postgres",[OLD],indirect=True)
def test_upgrade(postgres,boot,tmp_path,monkeypatch,capsys):
    assert os.environ["GITHUB_ACTIONS"]=="true" and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    db=postgres
    started=monotonic()
    directory=tmp_path/"backup"
    with stage("seed"):
        ca,cp=seed(db,boot,tmp_path,monkeypatch)
        assert counts(db)==OLD
        baseline=lan.digest_db(db.owner)
        RESULT.update(pending=os.environ["PENDING"],sourceTables=len(baseline[1]))
    with stage("snapshotRestoreUpgradeTwice"):
        report=lan.rehearse(tmp_path,directory)
        assert all(report[k] for k in ("restoreExactRows","replayExactRows","oldColumnRowsPreserved",
                                      "retainedBackupReadbackVerified","runtimeTransactionPassed","disposableDatabaseRemoved"))
        assert report["finalHeads"]==[NEW]
        assert lan.digest_db(db.owner)==baseline
    try:
        with stage("upgrade"):
            lan.require_ready(db.owner)
            monkeypatch.setenv("INV_MIGRATION_CHECK_ROLES","1")
            migrate(db.owner,"upgrade","head")
            assert counts(db)==NEW
            lan.assert_preserved(baseline[1],lan.digest_db(db.owner,baseline[0])[1],upgraded=True)
        with stage("transitionGuards"):
            user=install(db,boot)
            assert counts(db)==NEW
        with stage("expiredObserver"):
            with pytest.raises(ValueError):
                check_observer(boot,ca,cp)
            RESULT["originalPath"]="blocked by expired observer certificate"
        with stage("separateDiagnostic"):
            replacement=pki.authority()
            fresh=pki.issue(replacement,f"spiffe://saintvision.ai/tenant/{boot.tenant}/control-plane/epoch/{boot.grant['epoch']}")
            assert check_observer(boot,replacement,fresh)[0]==boot.tenant
            continuation(db,boot,tmp_path,user,capsys,monkeypatch,report["archiveSha256"])
            assert counts(db)==NEW
            after=lan.digest_db(db.owner,baseline[0])[1]
            for table in ("inv.nodes","inv.runs","inv.approval_requests","inv.node_probes","inv.node_channels"):
                assert after[table]==baseline[1][table]
            RESULT["pendingAndDraftsPreserved"]=True
    finally:
        with stage("restoreAfterStop"):
            rollback(db,directory,report["archiveSha256"],baseline)
            RESULT["totalSeconds"]=round(monotonic()-started,3)
