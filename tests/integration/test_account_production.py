"""One verified account creates a business project and a kernel draft, with distinct DB roles."""
from uuid import uuid4
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL
from fastapi.testclient import TestClient
import pytest

from jwt_support import jwt_fixture
from saintvision.ids import new_id
from inv.app import create_app
from inv.business_surface import configured_business


def test_account_project_and_kernel_use_same_identity_and_current_membership(env, tmp_path, monkeypatch):
    jwt=jwt_fixture(tmp_path,env.tenant)
    user=new_id('user')
    role='inv_business_test_'+uuid4().hex[:20]
    password=uuid4().hex
    with psycopg.connect(env.owner) as c:
        c.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS').format(sql.Identifier(role),sql.Literal(password)))
        c.execute(sql.SQL('GRANT inv_app TO {}').format(sql.Identifier(role)))
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'account test')",(env.tenant,uuid4().hex))
        c.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,'test')",(env.tenant,user,jwt.subject('owner')))
    info=conninfo_to_dict(env.runtime)
    url=URL.create('postgresql+psycopg',username=role,password=password,host=info['host'],
                   port=int(info['port']),database=info['dbname'])
    monkeypatch.setenv('INV_BUSINESS_DSN',url.render_as_string(hide_password=False))
    business=None
    try:
        business=configured_business(env.db,jwt.auth)
        with TestClient(create_app(env.db,jwt.auth,business=business),raise_server_exceptions=False) as client:
            headers={'Authorization':'Bearer '+jwt.token('owner'),'Idempotency-Key':uuid4().hex}
            project_input={'code':'account-'+uuid4().hex[:8],'displayName':'Test'}
            assert client.post('/v1/projects',json=project_input,headers=headers).status_code==403
            # Account registration is an operator prerequisite. No project, membership,
            # workspace, grant, or kernel link is inserted by the test.
            with psycopg.connect(env.owner) as c:
                assert not c.execute("SELECT FROM public.projects WHERE tenant_id=%s",(env.tenant,)).fetchall()
                c.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id) VALUES(%s,%s,%s)",
                          (env.tenant,user,jwt.subject('owner')))
            response=client.post('/v1/projects',json=project_input,headers=headers)
            assert response.status_code==201, response.text
            assert response.json()['kernelLinked'] and response.json()['kernelEnabled']
            replay=client.post('/v1/projects',json=project_input,headers=headers)
            assert replay.status_code==201 and replay.json()==response.json()
            project=response.json()['projectId']
            path='/v1/projects/'+project+'/runs'
            changed=client.post('/v1/projects',json={**project_input,'displayName':'Other'},headers=headers)
            assert changed.status_code==409
            with psycopg.connect(env.owner) as c:
                assert c.execute("SELECT can_request,can_approve FROM inv.project_grants "
                                 "WHERE tenant_id=%s AND project_id=%s",(env.tenant,project)).fetchall()==[(True,False)]
            assert client.get('/v1/projects/'+project,headers=headers).json()['kernelLinked'] is True
            response=client.post(path,json={},headers=headers)
            assert response.status_code==201, response.text
            assert response.json()['state']=='draft'
            run_id=response.json()['runId']
            result=client.get('/v1/runs/'+run_id+'/result',headers=headers)
            assert result.status_code==200, result.text
            assert result.json()['source']=='execution-kernel' and not result.json()['sealed']
            # No public.runs row exists: business CRUD cannot answer this call.
            response=client.post('/v1/projects/'+project+'/workspaces',json={'name':'work'},headers=headers)
            assert response.status_code==201, response.text
            workspace=response.json()['workspaceId']
            readiness=client.get('/v1/workspaces/'+workspace+'/execution-readiness',headers=headers)
            assert readiness.status_code==200, readiness.text
            checks={c['check']:c for c in readiness.json()['checks']}
            assert checks['kernel_request_permission']['satisfied'] and not readiness.json()['executable']
            # Exercise the operator tool with the same verified synthetic JWT identity.
            import sys
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
            import provision_account
            with psycopg.connect(env.owner, autocommit=True) as c:
                prepared = provision_account.apply(c, reason='synthetic JWT integration',
                    tenant=str(env.tenant), project=project, user=user,
                    subject=jwt.subject('owner'), grant='request')
            assert prepared['linked'] and not prepared['executionReady']
            assert response.json()['status']=='provisioning'
            status_path='/v1/workspaces/'+workspace+'/status'
            blocked=client.put(status_path,json={'status':'ready'},headers=headers)
            assert blocked.status_code==503, blocked.text
            status_headers=dict(headers, **{'Idempotency-Key':uuid4().hex})
            deleting=client.put(status_path,json={'status':'deleting'},headers=status_headers)
            assert deleting.status_code==200, deleting.text
            invalid=client.put(status_path,json={'status':'ready'},headers=headers)
            assert invalid.status_code==422, invalid.text
            with psycopg.connect(env.owner) as c:
                c.execute("UPDATE public.project_members SET role_code='viewer' WHERE tenant_id=%s AND project_id=%s",(env.tenant,project))
            assert client.put(status_path,json={'status':'deleting'},headers=status_headers).status_code==403
            headers['Idempotency-Key']=uuid4().hex
            assert client.post(path,json={},headers=headers).status_code==403
            assert client.get('/v1/projects',headers=headers).json()['projects'][0]['canRequest'] is False
            assert client.get('/v1/runs/'+run_id+'/result',headers=headers).status_code==403
    finally:
        if business is not None:
            business.state.engine.dispose()
        with psycopg.connect(env.owner) as c:
            c.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))


def test_business_factory_refuses_different_database_target_before_connecting(env, tmp_path, monkeypatch):
    jwt=jwt_fixture(tmp_path,env.tenant)
    monkeypatch.setenv('INV_BUSINESS_DSN','postgresql+psycopg://unused:unused@other.invalid:5432/other')
    with pytest.raises(ValueError,match='targets differ'):
        configured_business(env.db,jwt.auth)


def test_business_factory_rejects_database_owner(env, tmp_path, monkeypatch):
    jwt=jwt_fixture(tmp_path,env.tenant)
    info=conninfo_to_dict(env.owner)
    url=URL.create('postgresql+psycopg',username=info['user'],password=info['password'],
                   host=info['host'],port=int(info['port']),database=info['dbname'])
    monkeypatch.setenv('INV_BUSINESS_DSN',url.render_as_string(hide_password=False))
    with pytest.raises(ValueError,match='restricted business role'):
        configured_business(env.db,jwt.auth)
