"""The installation transaction requires the last closed step of the selected node."""
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from test_regular_renewal_fence import scope

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
def test_operator_renewal_scope(env, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import provision_renewal_scope as command

    scope(env)
    script = Path(__file__).resolve().parents[2] / "deploy/lan/transition/ledger.sql"
    with psycopg.connect(env.owner, autocommit=True) as c:
        c.execute(script.read_text(encoding="utf-8"))
        operation = uuid4()
        tenant_scope = env.tenant + "/" + env.epoch
        c.execute("""INSERT INTO sv_transition.operations VALUES
                  (%s,%s,repeat('a',64),'plan',NULL,repeat('b',64),'complete')""", (operation, tenant_scope))
        c.execute("INSERT INTO sv_transition.renewal_layouts VALUES (%s,%s,true,repeat('b',64))",
                  (tenant_scope, env.node))
        pin = c.execute("SELECT certificate_sha256 FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                        (env.tenant, env.node)).fetchone()[0]
        prior = (1, pin, "c"*64)
        data = dict(tenant_id=env.tenant, node_id=env.node, epoch=env.epoch, batch_sha256="e"*64,
                    publication="install", policy_version=7, certificate_sha256="d"*64, policy_sha256="f"*64,
                    channel_version=2, container_id="1"*64, proposal_sha256="2"*64)

        def run(**kw):
            return command.provision(c, data, prior, env.runtime_role, **kw)

        with pytest.raises(command.Refused, match="CLOSED_STEP"):
            run()
        c.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,1,%s)",
                  (operation, env.node, pin, prior[2]))
        with pytest.raises(command.Refused, match="DEDICATED_WORKER"):
            command.provision(c, data, prior, "inv_kernel")
        plan, attempt = run()
        assert not plan["existing"] and not attempt
        args = dict(apply=True, reason="renew", confirm=plan["confirm"])
        data["proposal_sha256"] = "3"*64
        with pytest.raises(command.Refused, match="CHECK_AGAIN"):
            run(**args)
        data["proposal_sha256"] = "2"*64
        result, attempt = run(**args)
        assert result["applied"]
        replay, same = run(**args)
        assert not replay["applied"] and same == attempt
        data["policy_version"] += 1
        with pytest.raises(command.Refused, match="EXISTING_SCOPE"):
            run(**args)
        assert c.execute("SELECT count(*) FROM public.audit_events WHERE target_id=%s", (env.node,)).fetchone() == (1,)
