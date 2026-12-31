"""Fresh, disposable PostgreSQL only. Real installation, retirement, votes and assignment gate."""

import pytest
import os
import json
import psycopg
from uuid import uuid4
from psycopg.types.json import Jsonb
from pg_full_schema import upgrade
from install_transition_guards import install
from five_fleet_containment import change_gate
from withdrawal_departure_fixture import departure_guard


def test_succession_clear(capsys):
    assert os.environ.get("WITHDRAWAL_DISPOSABLE") == "1"
    dsn = os.environ["TRANSITION_FIXTURE_DSN"]
    upgrade(dsn)
    tenant, epoch, auth, grant = map(str, [uuid4() for _ in range(4)])
    with psycopg.connect(dsn, autocommit=True) as db:
        q = db.execute
        q("CREATE ROLE withdrawal_ledger NOLOGIN NOINHERIT")
        q("GRANT CREATE ON DATABASE postgres TO withdrawal_ledger")
        install(db, "withdrawal_ledger")
        departure_guard(db, enabled=False)
        q("INSERT INTO inv.control_epoch VALUES(true,%s)", (epoch,))
        q("INSERT INTO inv.tenants VALUES(%s,'fixture')", (tenant,))
        change_gate(dsn, tenant, epoch, "kill")
        version = q("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone()[0]
        members = []
        final = {}
        from node_transition_closure import record_renewed_devices, _renewal_operation
        from node_transition_approval import digest

        scope = tenant + "/" + epoch

        def operation(phase, parent=None, *, where=scope, batch="a" * 64, plan="fixture"):
            ident = uuid4()
            q(
                "INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase,predecessor) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (ident, where, batch, plan, "b" * 64, phase, parent),
            )
            return ident

        def closed(ident, node, ver=2):
            q(
                "INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
                (ident, node, "c" * 64, ver, "d" * 64),
            )

        node = "nod_" + "1" * 26
        for label, opts in [
            ("missing", None),
            ("scope", dict(where=scope + "x")),
            ("batch", dict(batch="d" * 64)),
            ("plan", dict(plan="changed")),
            ("unfinished", {}),
            ("device", {}),
        ]:
            with db.transaction(force_rollback=True):
                first = operation("superseded")
                closed(first, node)
                if opts is not None:
                    operation("switched" if label == "unfinished" else "complete", first, **opts)
                with pytest.raises(ValueError):
                    _renewal_operation(db, scope, "other" if label == "device" else node, first, 2)

        with db.transaction(force_rollback=True):
            start = operation("switched")
            closed(start, node)
            assert _renewal_operation(db, scope, node, start, 2, allow_initial_switch=True) == start
            with pytest.raises(ValueError):
                _renewal_operation(db, scope, node, start, 2)
        with db.transaction(force_rollback=True):
            start = operation("superseded")
            operation("complete", start)
            with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
                operation("complete", start)
        with db.transaction(force_rollback=True):
            start = operation("superseded")
            child = operation("switched", start)
            closed(child, node)
            with pytest.raises(ValueError):
                _renewal_operation(db, scope, node, child, 2, allow_initial_switch=True)
        for hops in (0, 1, 2):
            with db.transaction(force_rollback=True):
                first = tail = operation("superseded" if hops else "complete")
                closed(first, node)
                for i in range(hops):
                    tail = operation("complete" if i == hops - 1 else "superseded", tail)
                assert _renewal_operation(db, scope, node, first, 2) == tail

        first = operation("superseded")
        mid = operation("superseded", first)
        tail = operation("complete", mid)
        bundles = {}
        receipts = {}
        for i in range(1, 7):
            node = "nod_" + str(i) * 26
            q(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,heartbeat_at,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,%s,clock_timestamp(),%s,0)",
                (tenant, node, "quarantined" if i == 6 else "online", epoch),
            )
            if i == 6:
                closed(first, node)
                bundles[node] = None
                break
            ver = 1 if i == 5 else 3
            cert = str(i) * 64
            q(
                "INSERT INTO inv.node_channels VALUES(%s,%s,%s,%s,'https://fixture.invalid',%s,now()+interval '3 days',true,true)",
                (tenant, node, epoch, ver, cert),
            )
            q(
                "INSERT INTO inv.node_resource_snapshots VALUES(%s,%s,%s,%s,clock_timestamp(),'{}')",
                (tenant, node, epoch, ver),
            )
            if i < 5:
                closed(first if i < 4 else tail, node)
                receipts[node] = "proof" + str(i)
                final[node] = digest(receipts[node].encode())
                bundles[node] = (None, dict(targetChannelVersion=ver, nextNodeCertificateSHA256=cert))
            members.append(
                dict(
                    nodeId=node,
                    channelVersion=ver,
                    certificate=cert,
                    operation=str(tail) if i < 5 else grant,
                    closeEvidence=final.get(node, cert),
                )
            )

        # With a mixed set of channel versions the committed disposition is
        # unavailable. Neither partial receipt sets nor a second missing host
        # can authorize a replacement. Check before writing any closure.
        from types import SimpleNamespace
        from node_replacement_registration import validate_slot
        from node_transition_closure import verify_interrupted_retirement
        import peer_policy_phase as policy
        state = dict(tenantId=tenant, epoch=epoch)
        active = {m["nodeId"]: (None, None, {"control-cert.pem": b""}) for m in members}
        batch = json.dumps(dict(schemaVersion=policy.BATCH_SCHEMA, nodes=[
            dict(nodeId=n, proposalDigest="d" * 64) for n in active])).encode()
        with db.transaction(force_rollback=True):
            for phase in ("prepared", "staging", "staged"):
                pilot = SimpleNamespace(_load_batch_journal=lambda root: dict(phase=phase))
                with pytest.raises(ValueError, match="complete survivor retirement"):
                    validate_slot(db, pilot, None, state, dict(tenant=tenant, epoch=epoch), False)
            with pytest.raises(ValueError, match="incomplete original committed fleet"):
                verify_interrupted_retirement(db, state, batch, active, {}, receipts)
            with pytest.raises(ValueError, match="exactly one interrupted device"):
                verify_interrupted_retirement(db, state, batch, active, {}, dict(list(receipts.items())[:3]))
            assert q("SELECT 1 FROM sv_transition.replacement_enrollments").fetchone() is None
            assert q("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (True,)

        def retire():
            with db.transaction():
                record_renewed_devices(
                    db,
                    dict(tenantId=tenant, epoch=epoch),
                    bundles,
                    receipts,
                    disposition=dict(removedNodeId=node, finalized=final),
                )

        # Existing channel versions stay under their original operation.
        # Only a newly signed next version can extend that history.
        with db.transaction(force_rollback=True):
            prior = members[0]["nodeId"]
            closed(first, prior, 3)
            with pytest.raises(ValueError, match="fresh channel version"):
                retire()
        retire()
        retire()
        assert q(
            "SELECT count(*) FROM sv_transition.closed_node_steps WHERE channel_version=2"
        ).fetchone() == (5,)
        for m in members[:4]:
            (m["operation"],) = q(
                "SELECT operation::text FROM sv_transition.closed_node_steps WHERE node_id=%s AND channel_version=3",
                (m["nodeId"],),
            ).fetchone()
            assert m["operation"] == str(tail)
        q(
            """INSERT INTO sv_transition.membership_withdrawals VALUES(%s,%s,%s,%s,1,%s,'node2','{}','{}',now()-interval '1 hour',%s,'{}','{}')""",
            (auth, tenant, epoch, "f" * 64, node, Jsonb(dict(remaining=members[:4]))),
        )
        q(
            """INSERT INTO sv_transition.replacement_enrollments VALUES(%s,%s,%s,%s,%s,%s,'{}',0,'{}','{}',now()-interval '2 minutes')""",
            (
                auth,
                grant,
                "a" * 64,
                members[-1]["nodeId"],
                cert,
                json.dumps(dict(disposition=dict(finalized=final))).encode(),
            ),
        )
        q(
            "INSERT INTO sv_transition.replacement_readiness VALUES(%s,'{}',%s,now()-interval '1 minute')",
            (grant, cert),
        )
        q(
            """INSERT INTO sv_transition.withdrawal_releases VALUES(%s,%s,%s,clock_timestamp()+interval '5 minutes',%s,'{}','{}','{}','{}',null)""",
            ("a" * 64, auth, version, Jsonb(members)),
        )
        # Prove that the fresh quorum cannot compensate for a stale observation.
        q(
            "UPDATE inv.node_resource_snapshots SET received_at=now()-interval '16 seconds' WHERE node_id=%s",
            (members[0]["nodeId"],),
        )
        with pytest.raises(
            psycopg.errors.RaiseException, match="survivor closure, fresh channel or heartbeat changed"
        ) as exc:
            change_gate(dsn, tenant, epoch, "clear")
        from transition_failure_location import report_refusal, public_refusal

        report_refusal(exc.value, "clear")
        line = capsys.readouterr().err.strip().splitlines()[-1]
        assert line == "renewal-refused clear RaiseException survivor-readiness" and public_refusal(line)
        assert q("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (
            True,
        )
        q(
            "UPDATE inv.node_resource_snapshots SET received_at=clock_timestamp() WHERE tenant_id=%s",
            (tenant,),
        )
        change_gate(dsn, tenant, epoch, "clear")
        assert q("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (
            False,
        )
