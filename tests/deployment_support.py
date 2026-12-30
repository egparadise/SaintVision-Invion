"""Seed kernel decisions for service tests that build a version before commit.

The real HTTP approval tests use separate non-owner kernel and business logins.
These older rollback tests need all writes inside one transaction. Only the
fixture can switch to its owner, and the product always runs as inv_app.
"""
import hashlib
import uuid

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from saintvision.ids import new_id


def deployment_session(owner_engine):
    session = Session(owner_engine, expire_on_commit=False)

    @event.listens_for(session, "after_begin")
    def business_role(session, transaction, connection):
        connection.execute(text("SET LOCAL ROLE inv_app"))

    return session


def seed_decisions(conn, tenant, actor, version_id, environment, ids):
    project = conn.scalar(text("""
        SELECT m.project_id FROM models m JOIN model_versions v USING(tenant_id,model_id)
        WHERE v.tenant_id=:t AND v.model_version_id=:v"""), dict(t=tenant, v=version_id))
    args = dict(t=tenant, p=project, v=version_id, env=environment, e=uuid.uuid4())
    conn.execute(text("INSERT INTO inv.control_epoch VALUES(true,:e) ON CONFLICT(singleton) DO UPDATE SET epoch=:e"), args)
    conn.execute(text("INSERT INTO inv.tenants VALUES(:t,'fixture') ON CONFLICT DO NOTHING"), args)
    conn.execute(text("INSERT INTO inv.projects VALUES(:t,:p) ON CONFLICT DO NOTHING"), args)
    conn.execute(text("INSERT INTO inv.business_projects(tenant_id,project_id) VALUES(:t,:p) ON CONFLICT DO NOTHING"), args)
    subjects = []
    for uid in (new_id("user"), actor, new_id("user")):
        sub = "oidc:" + hashlib.sha256(uid.encode()).hexdigest()
        subjects.append(sub)
        actor_args = dict(**args, u=uid, s=sub)
        if uid == actor:
            conn.execute(text("UPDATE public.users SET external_subject=:s WHERE user_id=:u"), actor_args)
        else:
            conn.execute(text("INSERT INTO users(tenant_id,user_id,external_subject,display_name) VALUES(:t,:u,:s,'test')"), actor_args)
        conn.execute(text("INSERT INTO project_members(tenant_id,project_id,user_id,role_code) VALUES(:t,:p,:u,'owner')"), actor_args)
        conn.execute(text("INSERT INTO inv.business_subjects(tenant_id,subject_id,user_id) VALUES(:t,:s,:u)"), actor_args)
        conn.execute(text("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve) VALUES(:t,:p,:s,true,true)"), actor_args)
    for aid in ids:
        conn.execute(text("""
            INSERT INTO public.deployment_approvals(tenant_id,project_id,approval_id,model_id,
              model_version_id,version,environment,content_sha256,requester,recovery_epoch,expires_at)
            SELECT :t,:p,:a,model_id,:v,version,:env,content_sha256,:r,:e,clock_timestamp()+interval '4 minutes'
            FROM model_versions WHERE tenant_id=:t AND model_version_id=:v"""),
            dict(**args, a=aid, r=subjects[0]))
        for voter in subjects[1:]:
            conn.execute(text("INSERT INTO deployment_votes(tenant_id,approval_id,voter) VALUES(:t,:a,:s)"),
                         dict(t=tenant, a=aid, s=voter))


def decisions(session, catalogue, built, environment="pilot"):
    session.flush()
    conn = session.connection()
    assert conn.scalar(text("SELECT current_user")) == "inv_app"
    conn.execute(text("RESET ROLE"))
    ids = [new_id("approval"), new_id("approval")]
    seed_decisions(conn, catalogue["tenant_a"], catalogue["user_id"],
                   built["version"].model_version_id, environment, ids)
    conn.execute(text("SET LOCAL ROLE inv_app"))
    assert conn.scalar(text("SELECT current_user")) == "inv_app"
    built["approval_id"], built["next_approval_id"] = ids
