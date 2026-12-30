"""First interactive identity on a migrated database with only the recovery epoch."""
import json
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL
import pytest
from fastapi.testclient import TestClient

from inv.ids import new_id
from jwt_support import jwt_fixture
from saintvision.ids import new_id as business_id
from saintvision.server import create_app
from tools import provision_account

pytestmark = pytest.mark.postgres


def workspace(tmp_path):
    from pki_support import authority, credentials, issue
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
    ca = authority()
    tls = credentials(tmp_path, ca, issue(ca, "urn:synthetic:client"))
    key = tmp_path / "signer"
    key.write_bytes(Ed25519PrivateKey.generate().private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key.chmod(0o600)
    root = tmp_path / "working"
    root.mkdir(mode=0o700)
    return dict(workingRoot=str(root), nodeId=new_id("nod"),
                resources=dict(cpu=new_id("res"), memory=new_id("res")),
                profile=dict(version="synthetic", images=["sha256:"+"a"*64], executables=["/usr/bin/python"]),
                policyVersion="synthetic", signingKeyFile=str(key), tls={k:str(v) for k,v in tls.items()})


def test_first_identity(postgres, tmp_path, monkeypatch, capsys, record_property):
    tenant, epoch = str(uuid4()), str(uuid4())
    user, sub = business_id("user"), uuid4().hex
    identity = jwt_fixture(tmp_path, tenant)
    config = tmp_path / "api.json"
    data = dict(business=True, identity=dict(tenant_id=tenant, issuer=identity.issuer,
                audience=identity.audience, client_ids=["synthetic-web"], jwks_file=str(identity.path)))
    if sys.platform == "linux":
        data["workspace"] = workspace(tmp_path)
    config.write_text(json.dumps(data))
    config.chmod(0o600)
    monkeypatch.setenv("INV_API_CONFIG", str(config))
    monkeypatch.setenv("INV_PROVISION_DSN", postgres.owner)
    monkeypatch.setenv("INV_RUNTIME_DSN", postgres.runtime)
    monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch)
    role, password = "inv_first_" + uuid4().hex, uuid4().hex
    info = conninfo_to_dict(postgres.runtime)
    url = URL.create("postgresql+psycopg", username=role, password=password, host=info["host"],
                     port=int(info["port"]), database=info["dbname"])
    monkeypatch.setenv("INV_BUSINESS_DSN", url.render_as_string(hide_password=False))
    with psycopg.connect(postgres.owner) as db:
        db.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) "
                   "ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
        db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
            sql.Identifier(role), sql.Literal(password)))
        db.execute(sql.SQL("GRANT inv_app TO {}").format(sql.Identifier(role)))
        for table in ("public.tenants","inv.tenants","public.users","inv.business_subjects"):
            assert db.execute(f"SELECT FROM {table} WHERE tenant_id=%s", (tenant,)).fetchone() is None
    try:
        args = ["--tenant", tenant, "--user", user, "--issuer", identity.issuer, "--sub", sub]
        with pytest.raises(SystemExit):
            provision_account.main(args + ["--check"])
        apply = args + ["--account-only", "--apply", "--reason", "first login"]
        assert provision_account.main(args + ["--account-only", "--check"]) == 1
        for _ in range(2):
            assert provision_account.main(apply) == 0
        for original, other in [(tenant,str(uuid4())), (identity.issuer, "https://other.invalid"),
                                (user,business_id("user")), (sub,uuid4().hex)]:
            refused = apply.copy()
            refused[refused.index(original)] = other
            assert provision_account.main(refused) == 2
        output = "".join(capsys.readouterr())
        assert all(value not in output for value in (sub, user, identity.subject(sub)))
        with psycopg.connect(postgres.owner) as db:
            assert db.execute("SELECT project_id,grant_scope FROM inv.account_provisioning_events "
                              "WHERE tenant_id=%s",(tenant,)).fetchall() == [(None,"account-only")]
            for table in ("inv.project_grants","inv.business_admin_grants","public.project_members"):
                assert db.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(tenant,)).fetchone() == (0,)
            with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
                db.execute("""INSERT INTO inv.account_provisioning_events
                    SELECT tenant_id,%s,NULL,user_id,subject_id,'request',recovery_epoch,operator_name,
                           reason,created_links,created_at FROM inv.account_provisioning_events WHERE tenant_id=%s""",
                           (uuid4(),tenant))
        with TestClient(create_app(), client=("127.0.0.1", 51811)) as client:
            from integrated_writes import observe_writes
            observe_writes(client, record_property)
            def post(path, payload):
                return client.post("/v1/projects"+path, json=payload, headers={
                    "Authorization":"Bearer "+identity.token(sub),"X-Inv-Tenant":tenant,
                    "Idempotency-Key":uuid4().hex})
            project = post("",dict(code="first-team",displayName="Team"))
            assert project.status_code == 201
            result = post("/"+project.json()["projectId"]+"/workspaces", dict(name="sandbox"))
            assert result.status_code == 201
            assert result.json()["status"] == ("ready" if sys.platform == "linux" else "provisioning")
        with psycopg.connect(postgres.owner) as db:
            assert db.execute("SELECT can_request,can_approve FROM inv.project_grants WHERE tenant_id=%s",
                              (tenant,)).fetchall() == [(True,False)]
    finally:
        with psycopg.connect(postgres.owner) as db:
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def target(tenant=None, user=None, sub=None):
    return provision_account.identity(tenant or str(uuid4()), None, user or business_id("user"),
                                      "https://synthetic.invalid", sub or uuid4().hex, None,
                                      account_only=True)


def test_existing_operator_is_refused(env):
    item = target(tenant=env.tenant)
    with psycopg.connect(env.owner, autocommit=True) as db:
        db.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_git) "
                   "VALUES(%s,%s,%s,true)", (env.tenant,item["subject"],uuid4()))
        with pytest.raises(provision_account.ProvisioningRefused,match="operator"):
            provision_account.apply(db,reason="bootstrap",**item)
        assert not db.execute("SELECT FROM public.users WHERE user_id=%s",(item["user"],)).fetchone()


@pytest.mark.parametrize("variant", ["same", "tenant", "user", "subject"])
def test_concurrent_bootstrap(env, variant):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    tenant, user, sub = str(uuid4()), business_id("user"), uuid4().hex
    barrier = Barrier(4)
    def run(_):
        item = target(tenant if variant in ("same","subject") else None,
                      user if variant in ("same","user") else None,
                      sub if variant != "user" else None)
        with psycopg.connect(env.owner,autocommit=True) as db:
            barrier.wait(timeout=10)
            try:
                return bool(provision_account.apply(db,reason="bootstrap",**item)["auditId"])
            except provision_account.ProvisioningRefused as exc:
                assert "conflict" in str(exc)
                return None
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, range(4)))
    assert results.count(True) == 1
    assert results.count(None) == (0 if variant=="same" else 3)
    with psycopg.connect(env.owner) as db:
        assert db.execute("SELECT count(*) FROM inv.account_provisioning_events "
                          "WHERE user_id=%s OR subject_id=%s",
                          (user,target(sub=sub)["subject"])).fetchone() == (1,)


def test_audit_prevents_downgrade(env):
    from importlib import import_module
    from sqlalchemy import create_engine
    from sqlalchemy.exc import DBAPIError
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with psycopg.connect(env.owner,autocommit=True) as db:
        provision_account.apply(db,reason="bootstrap",**target())
    engine = create_engine("postgresql+psycopg://",creator=lambda: psycopg.connect(env.owner))
    try:
        with pytest.raises(DBAPIError, match="cannot discard account-only audit history"):
            with engine.begin() as db, Operations.context(MigrationContext.configure(db)):
                import_module("migrations.versions.0088_account_only").downgrade()
    finally:
        engine.dispose()
