"""Synthetic test-only loopback TLS transport for the unmodified approval regression."""
from contextlib import contextmanager
from pathlib import Path
import hashlib, json, os, ssl, traceback
import httpx, psycopg, pytest
import test_approval_only_postgres as suite
from test_approval_only_postgres import api, transition, approval
from official_install import served_prod_app, free_port
from test_portal_login_journey_harness import _generate_server_cert, _generate_test_ca

@pytest.mark.postgres
@pytest.mark.parametrize("single,issuance", [(False,False),(True,False),(True,True)])
def test_over_tls(api,transition,single,issuance,monkeypatch,tmp_path):
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    record=Path(os.environ["RUNNER_TEMP"])/"tls-results"
    def note(flag):
        with record.open("a") as out:
            print(flag,file=out)
    key,ca,pem,_=_generate_test_ca("Disposable loopback")
    _,crt,priv=_generate_server_cert(key,ca,"127.0.0.1")
    (tmp_path/"server-chain.pem").write_bytes(crt)
    (tmp_path/"server-key.pem").write_bytes(priv)
    @contextmanager
    def transport(app):
        port=free_port()
        with served_prod_app(app,port,tmp_path), httpx.Client(base_url=f"https://127.0.0.1:{port}",
                verify=ssl.create_default_context(cadata=pem.decode()),trust_env=False,timeout=15) as client:
            def capture(r):
                if r.url.path.endswith("/approval-mode") and r.status_code==503:
                    r.read()
                    if r.json()["code"]=="AUTH-0031":
                        note("busy")
            client.event_hooks["response"].append(capture)
            yield client
    monkeypatch.setattr(suite,"TestClient",transport)
    with psycopg.connect(api.e.owner) as conn:
        definition,=conn.execute("SELECT pg_get_functiondef('sv_transition.approval_target_matches(uuid,uuid,uuid,text,text,text,boolean)'::regprocedure)").fetchone()
        ref="07352b067fe7cd67aff861bd558b5c8d660601d11f31a0441ee7ca3f21ee7cf0" if os.environ["CASE"]=="old" else "ab68a630063c0ed9fb6690fcd00b3d11b83ea62a6b610027c9572037172bd397"
        assert hashlib.sha256(definition.encode()).hexdigest()==ref
        note("pinned")
    try:
        suite.test_only_pinned_successor_can_be_reviewed_and_decided(api,transition,single,issuance,monkeypatch)
    except Exception as exc:
        for f in traceback.extract_tb(exc.__traceback__):
            if f.filename.endswith("test_approval_only_postgres.py"):
                note("line_"+str(f.lineno))
                if os.environ["CASE"]=="old" and "list(pool.map(fetch, paths))" in f.line and isinstance(exc,AssertionError):
                    note("old_conflict")
                    return
        raise
    assert os.environ["CASE"]!="old"
    note("passed")
