"""Pre-enrollment admission using the installed, reviewed pilot's archive verifier."""
from pathlib import Path

from node_membership_approval import bind, claim, verify
from node_transition_approval import require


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
    archive = pilot._verify_batch_archive(path, state, journal, batch_raw, batch, bundles, conn)
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (grant["tenant"],))
    conn.execute("LOCK TABLE inv.nodes IN SHARE ROW EXCLUSIVE MODE")
    registered = conn.execute(
        "SELECT node_id FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id FOR SHARE",
        (grant["tenant"],)).fetchall()
    require(sorted(bundles) == sorted(row[0] for row in registered),
            "registered membership differs from finalized archive")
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

def main(argv=None):
    import argparse
    import sys
    import psycopg

    from node_transition_approval import TRUST, digest, secure

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--signature", required=True, type=Path)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    # This sidecar is installed beside the unchanged, reviewed PC3 normal pilot.
    # The transition adapter's older copy cannot validate finalized archives.
    program = secure(Path(__file__).resolve().with_name("lan_pilot.py"))
    require(digest(program.read_bytes()) ==
            "2c626540f495499423b707b063a6cab6a53e1be3af8c324f46af88a94ac8f652",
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
            phase = claim_finalized_addition(pilot, conn, state_path, raw, signature, TRUST,
                                             resume=args.resume)
    print(phase, file=sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Membership claim failed ({type(error).__name__}).") from None
