"""Read-only CPU work checks shared by CA transition and ordinary batch renewal."""
import psycopg


class PendingWorkError(ValueError):
    """A scoped database query found outstanding work on the requested cohort."""


def check_pending_work(conn, tenant, nodes):
    if not nodes or len(set(nodes)) != len(nodes):
        raise ValueError("exact nonempty renewal cohort required")
    if conn.execute(
        "SELECT 1 FROM inv.execution_sessions WHERE tenant_id=%s AND node_id=ANY(%s) "
        "AND node_state<>'stopped' LIMIT 1", (tenant,nodes)).fetchone() is not None:
        raise PendingWorkError("node has an unsettled execution session; stop renewal")
    if conn.execute(
        "SELECT 1 FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id) "
        "WHERE r.tenant_id=%s AND r.node_id=ANY(%s) AND l.released_at IS NULL LIMIT 1",
        (tenant,nodes)).fetchone():
        raise PendingWorkError("node has an active resource lease; stop renewal")
    if conn.execute(
        "SELECT 1 FROM inv.tool_claims c WHERE c.tenant_id=%s AND c.node_id=ANY(%s) "
        "AND NOT EXISTS (SELECT FROM inv.node_stop_receipts r WHERE r.tenant_id=c.tenant_id "
        "AND r.command_id=c.command_id AND r.claim_id=c.claim_id) LIMIT 1",
        (tenant,nodes)).fetchone():
        raise PendingWorkError("CPU work lacks a terminal receipt; stop renewal")
    if conn.execute(
        "SELECT 1 FROM inv.execution_deliveries WHERE tenant_id=%s AND node_id=ANY(%s) "
        "AND phase<>'stopped' LIMIT 1", (tenant,nodes)).fetchone():
        raise PendingWorkError("node has a pending execution delivery; stop renewal")
    if conn.execute(
        "SELECT 1 FROM inv.runs r JOIN inv.tool_claims c USING(tenant_id,project_id,run_id) "
        "WHERE c.tenant_id=%s AND c.node_id=ANY(%s) "
        "AND r.state NOT IN ('succeeded','failed','cancelled') LIMIT 1",
        (tenant,nodes)).fetchone():
        raise PendingWorkError("node has unsettled CPU work; stop renewal")


def before_regular_batch(state, nodes, *, pending_enrollments=(), authorized_bridge=False, leaf_seconds=None, pilot=None, path=None, revocations=None):
    marked = any(entry.get("credentialRevoked") is True
                                       for entry in state.get("nodes", []))
    if marked and (not pilot or not path or pending_enrollments or authorized_bridge):
        raise ValueError("renewal stopped: certificate revoked; the previous batch still requires "
                         "every signed member; no authorized departure handoff exists")
    with psycopg.connect(state["adminDSN"]) as conn:
        if not marked:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(state["tenantId"],))
        excluded = set()
        if not marked and pilot and conn.execute(
                "SELECT to_regclass('inv.renewal_departures') IS NOT NULL").fetchone()[0]:
            if conn.execute("SELECT 1 FROM inv.renewal_departures WHERE tenant=%s AND epoch=%s LIMIT 1",
                            (state["tenantId"], state["epoch"])).fetchone():
                raise ValueError("local revocation markers missing")
        if marked:
            from node_renewal_survivors import history, validate_inventory, withdrawn_devices
            records = history(conn, state)
            journal = pilot._load_batch_journal(path)
            excluded = set(records) | set(withdrawn_devices(conn, state))
            if not journal or not excluded or set(nodes) != validate_inventory(conn, pilot, path, state, records):
                raise ValueError("missing signed renewal history or journal")
            pins = pilot._load_revocations(revocations)
            for doc, _, _ in records.values():
                if not {doc["oldCertificate"], doc["nextCertificate"]} <= pins:
                    raise ValueError("revoked certificate missing from registry")
        if leaf_seconds is not None and len(nodes)<5 and conn.execute(
                "SELECT to_regclass('sv_transition.operations') IS NOT NULL").fetchone()[0]:
            active=conn.execute("SELECT 1 FROM sv_transition.operations WHERE scope=%s AND phase='switched' LIMIT 1",
                                (state["tenantId"]+"/"+state["epoch"],)).fetchone()
            if active and (type(leaf_seconds) is not int or not 60 <= leaf_seconds <= 72*3600-300):
                raise ValueError("incomplete fleet requires at most 72 hours including backdate")
        if not authorized_bridge and not pending_enrollments and conn.execute(
                "SELECT to_regclass('sv_transition.membership_additions') IS NOT NULL").fetchone()[0]:
            if conn.execute("SELECT 1 FROM sv_transition.membership_additions WHERE tenant=%s AND epoch=%s "
                            "AND phase IN ('claimed','enrolled') LIMIT 1",
                            (state["tenantId"],state["epoch"])).fetchone():
                raise ValueError("unfinished membership: complete succession or cancel the unstarted claim before renewal")
        if state.get("origin") == "fleet-founding":
            if not conn.execute("""
                SELECT 1 FROM sv_transition.fleet_foundings f JOIN sv_transition.operations o USING(operation,scope)
                WHERE o.operation=%s AND o.scope=%s AND o.digest=%s AND o.phase='complete'
            """, (state["operation"],state["tenantId"]+"/"+state["epoch"],state["approvalDigest"])).fetchone():
                raise ValueError("founding has not closed")
        if state.get("origin") == "fleet-founding" or conn.execute("SELECT to_regclass('sv_transition.preserved_registrations') IS NOT NULL").fetchone()[0]:
            from node_preserved_registration import check_inventory, effective_members
            preserved = check_inventory(conn,state["tenantId"],state["epoch"],lock=False)
            from node_founding_legacy import verified_legacy_ids
            retired = verified_legacy_ids(conn, state["tenantId"], state["epoch"])
            registered = [row[0] for row in conn.execute(
                "SELECT node_id FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id",(state["tenantId"],))]
            actual = set(effective_members(registered, [*preserved, *retired])) - excluded
            required = set(nodes)
            pending = set(pending_enrollments)
            # The transition monitors pending work on all signed slots, including
            # individually named future enrollments. An ordinary batch has no such slots.
            if (not pending.issubset(required) or (set(preserved) | retired).intersection(required)
                    or not required - pending <= actual <= required):
                raise ValueError("live renewal cohort differs from the preserved registration inventory")
        check_pending_work(conn, state["tenantId"], nodes)
