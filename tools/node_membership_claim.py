"""Pre-enrollment admission using the installed, reviewed pilot's archive verifier."""
from pathlib import Path

from node_membership_approval import bind, claim, verify
from node_preserved_registration import check_inventory, effective_members
from node_transition_approval import digest, require


def resumed_membership(grant, raw, receipt, registered, archived, resume):
    """The enrollment receipt commits atomically with the one new database membership."""
    if resume:
        require(receipt and receipt[0] == digest(raw) and receipt[1] in ("claimed", "enrolled"),
                "no matching incomplete membership receipt")
    else:
        require(receipt is None, "membership authorization already consumed")
    enrolled = resume and receipt[1] == "enrolled"
    expected = grant["after"] if enrolled else grant["before"]
    require(registered == expected and archived == grant["before"],
            "registered membership differs from signed handover")
    return enrolled


def claim_finalized_addition(pilot, conn, path, raw, signature, trust, *, resume=False):
    """Caller holds the scope advisory lock and the ordinary leaf-writer file lock."""
    grant = verify(raw, signature, trust)
    state = pilot.load(path)
    require((state["tenantId"], state["epoch"]) == (grant["tenant"], grant["epoch"]),
            "membership scope differs")
    journal = pilot._load_batch_journal(path)
    require(journal and journal["phase"] == "finalized", "membership requires a finalized predecessor")
    source = Path(journal["bundlePath"])
    batch_raw, batch, bundles = pilot._batch_material(source)
    pilot.worker_rotation._require_settled_archive(pilot._batch_archive_path(path, batch))
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (grant["tenant"],))
    conn.execute("LOCK TABLE inv.nodes IN SHARE ROW EXCLUSIVE MODE")
    registered = sorted(row[0] for row in conn.execute(
        "SELECT node_id FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id FOR SHARE", (grant["tenant"],)))
    preserved = check_inventory(conn,grant["tenant"],grant["epoch"])
    require(not set(preserved).intersection(grant["after"]), "preserved identity cannot enter the fleet")
    registered = effective_members(registered,preserved)
    local = sorted(node["nodeId"] for node in pilot.active_configured_nodes(state))
    prior = conn.execute("SELECT grant_digest,phase FROM sv_transition.membership_additions "
                         "WHERE grant_id=%s FOR UPDATE",(grant["id"],)).fetchone()
    enrolled = resumed_membership(grant, raw, prior, registered, sorted(bundles), resume)
    if enrolled:
        channel = conn.execute(
            "SELECT version,certificate_sha256,recovery_epoch::text,enabled FROM inv.node_channels "
            "WHERE tenant_id=%s AND node_id=%s FOR SHARE",(grant["tenant"],grant["added"])).fetchone()
        require(channel == (1,grant["certificate"],grant["epoch"],True),
                "resumed enrollment channel differs")
    if local == grant["before"]:
        archive = pilot._verify_batch_archive(path,state,journal,batch_raw,batch,bundles,conn)
    else:
        require(enrolled and local == grant["after"], "installed membership differs from signed handover")
        archive = pilot._verify_addition_archive(path,state,journal,batch_raw,batch,bundles,conn,grant)
        added = pilot.node_by_id(state,grant["added"])
        leaf = pilot.worker_rotation._regular(pilot.node_certificate_path(path,state,added))
        require(pilot.fingerprint(pilot.x509.load_pem_x509_certificate(leaf)) == grant["certificate"],
                "installed addition leaf differs")
    reservation = conn.execute(
        "SELECT r.node_id,r.leaf_digest,r.slot FROM sv_transition.reservations r "
        "JOIN sv_transition.operations o ON (r.operation=o.operation AND r.scope=o.scope) "
        "WHERE r.scope=%s AND r.node_id=%s AND o.phase='switched' FOR UPDATE OF r,o",
        (grant["tenant"] + "/" + grant["epoch"], grant["added"])).fetchone()
    required_slot = {3: "node1", 4: "node5"}.get(len(bundles))
    require(required_slot and reservation and reservation[2] == required_slot,
            "no active reservation for the next enrollment slot")
    bind(grant, tenant=state["tenantId"], epoch=state["epoch"], archive=archive,
         registered=list(bundles), reserved=reservation[0], leaf=reservation[1],
         generation=len(bundles)-2)
    # Archive verification may take time. Recheck expiry before committing the claim.
    verify(raw, signature, trust)
    return claim(conn, grant, raw, resume=resume)

def replace_membership(conn, raw, signature, trust):
    """Replace exactly one incomplete authority while its enrollment and bridge receipts are locked."""
    from node_membership_approval import SUCCESSION

    grant = verify(raw, signature, trust)
    require(grant["purpose"] == SUCCESSION, "separate signed membership succession required")
    scope = grant["tenant"] + "/" + grant["epoch"]
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))", (scope,)).fetchone()[0],
            "another membership writer is active")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (grant["tenant"],))
    conn.execute("LOCK TABLE inv.nodes, inv.node_channels IN SHARE ROW EXCLUSIVE MODE")
    row = conn.execute(
        "SELECT tenant::text,epoch::text,generation,previous_archive,before_nodes,after_nodes,added_node,"
        "leaf_digest,grant_digest,phase FROM sv_transition.membership_additions WHERE grant_id=%s FOR UPDATE",
        (grant["id"],)).fetchone()
    bound = ("tenant","epoch","generation","previousArchive","before","after","added","certificate","predecessor","phase")
    require(row == tuple(grant[field] for field in bound), "membership predecessor or scope changed")
    bridge = conn.execute(
        "SELECT phase,grant_digest,candidate_digest,node_evidence FROM sv_transition.successor_batches "
        "WHERE kind='membership' AND authority_id=%s FOR UPDATE", (grant["id"],)).fetchone()
    if bridge:
        require(bridge[:3] == ("prepared",grant["predecessor"],grant["candidate"]) and bridge[3]
                and digest(bytes(bridge[3])) == grant["receipt"], "prepared handover differs")
    else:
        require(grant["candidate"] is None and grant["receipt"] is None, "prepared handover missing")
    excluded = check_inventory(conn, grant["tenant"], grant["epoch"])
    registered = [r[0] for r in conn.execute(
        "SELECT node_id FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id", (grant["tenant"],))]
    enrolled = grant["phase"] == "enrolled"
    require(effective_members(registered, excluded) == grant["after" if enrolled else "before"]
            and set(excluded).isdisjoint(grant["after"]), "membership differs at succession")
    channel = conn.execute("SELECT recovery_epoch::text,version,certificate_sha256,enabled FROM inv.node_channels "
                           "WHERE tenant_id=%s AND node_id=%s", (grant["tenant"],grant["added"])).fetchone()
    require(channel == ((grant["epoch"],1,grant["certificate"],True) if enrolled else None),
            "membership channel differs at succession")
    reserved = conn.execute("SELECT r.slot,r.leaf_digest FROM sv_transition.reservations r "
                            "JOIN sv_transition.operations o USING(operation,scope) WHERE r.scope=%s AND r.node_id=%s "
                            "AND o.phase='switched' FOR UPDATE OF r,o", (scope,grant["added"])).fetchone()
    require(reserved == ({3:"node1",4:"node5"}[len(grant["before"])],grant["certificate"]),
            "membership reservation differs at succession")
    verify(raw, signature, trust)
    replacement = digest(raw)
    conn.execute("INSERT INTO sv_transition.membership_succession(grant_id,predecessor,successor,signed_grant,"
                 "signature,phase) VALUES(%s,%s,%s,%s,%s,%s)",
                 (grant["id"],grant["predecessor"],replacement,raw,signature,grant["phase"]))
    conn.execute("UPDATE sv_transition.membership_additions SET grant_digest=%s WHERE grant_id=%s",
                 (replacement,grant["id"]))
    if bridge:
        # Preserve the original admission floor and its operator evidence byte for byte.
        conn.execute("UPDATE sv_transition.successor_batches SET grant_digest=%s "
                     "WHERE kind='membership' AND authority_id=%s",(replacement,grant["id"]))
    return grant["phase"]


def main(argv=None):
    import argparse
    import sys
    import psycopg

    from node_transition_approval import TRUST, digest, secure

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--signature", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--replace-approval", action="store_true")
    args = parser.parse_args(argv)
    # This sidecar is installed beside the deterministic successor built from the reviewed normal pilot.
    # The transition adapter's older copy cannot validate finalized archives.
    program = secure(Path(__file__).resolve().with_name("lan_pilot.py"))
    require(digest(program.read_bytes()) ==
            "4194821ed687c21830fc2e3c49057f83a12c07fd43060e40e533d46afaec11bb",
            "installed normal renewal pilot revision differs")
    import lan_pilot as pilot
    raw = secure(args.approval).read_bytes()
    signature = secure(args.signature).read_bytes()
    secure(TRUST / "operator.pub")
    secure(TRUST / "operator.spki-sha256")
    grant = verify(raw, signature, TRUST)
    state_path = secure(args.state)
    with pilot.exclusive_file(state_path / "leaf-rotation.lock"):
        state = pilot.load(state_path)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout = '5s'")
            scope = grant["tenant"] + "/" + grant["epoch"]
            require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                                 (scope,)).fetchone()[0], "another membership writer is active")
            require((state["tenantId"], state["epoch"]) == (grant["tenant"],grant["epoch"]), "scope differs")
            if args.replace_approval:
                phase = replace_membership(conn,raw,signature,TRUST)
            else:
                phase = claim_finalized_addition(pilot, conn, state_path, raw, signature, TRUST, resume=args.resume)
    print(phase, file=sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Membership claim failed ({type(error).__name__}).") from None
