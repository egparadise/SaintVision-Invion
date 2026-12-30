"""Accept an independently verified restore for the current post-withdrawal fleet."""
from uuid import UUID

from psycopg.types.json import Jsonb

from node_departure_receipt import canonical, digest, read_chain, stamp
from node_fixed_backup import retained_backups, signed_document, verify_private_backup
from node_finalization_release import age_authenticator
from node_transition_approval import HEX, TRUST, require, secure

BACKUP = "saintvision/post-withdrawal-backup/v1"
RESTORE = "saintvision/post-withdrawal-restore/v1"


def record_verified_restore(conn, *, tenant, epoch, original_commit_sha256,
                            directory, recovery_identity, backup_raw, backup_signature,
                            restore_raw, restore_signature):
    """Record evidence while the existing closed assignment gate is locked."""
    chain = read_chain(conn, tenant=tenant, epoch=epoch, original_commit_sha256=original_commit_sha256)
    require(chain, "a confirmed withdrawal is required")
    latest = chain[-1]
    gate = conn.execute("""
        SELECT version FROM inv.tenant_controls WHERE tenant_id=%s AND kill_switch
        FOR UPDATE NOWAIT
    """, (tenant,)).fetchone()
    require(gate is not None, "assignment gate must be closed")
    now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    backup_trust = TRUST / "withdrawal-backup"
    restore_trust = TRUST / "withdrawal-restore"
    backup = signed_document(backup_raw, backup_signature, BACKUP, backup_trust, at=now)
    restore = signed_document(restore_raw, restore_signature, RESTORE, restore_trust, at=now)
    require(secure(backup_trust / "operator.spki-sha256").read_text("ascii").strip()
            != secure(restore_trust / "operator.spki-sha256").read_text("ascii").strip(),
            "distinct backup and restore signers required")
    scope = dict(tenant=str(tenant), epoch=str(epoch), receiptSha256=latest["receiptSha256"],
                 originalCommitSha256=original_commit_sha256, gateVersion=gate[0])
    require(set(backup) == set(scope) | {"purpose", "expires", "members", "backups"}
            and all(backup[key] == value for key, value in scope.items())
            and type(backup["gateVersion"]) is int, "backup scope differs")
    members = backup["members"]
    expected_nodes = sorted(m["nodeId"] for m in latest["remaining"])
    added = conn.execute("""
        SELECT e.node_id,e.certificate,e.grant_id::text,r.floor_sha
        FROM sv_transition.membership_withdrawals w
        JOIN sv_transition.replacement_enrollments e ON e.withdrawal_id=w.authorization_id
        LEFT JOIN sv_transition.replacement_readiness r USING(grant_id)
        WHERE w.tenant=%s AND w.epoch=%s AND w.receipt->>'receiptSha256'=%s
    """, (tenant,epoch,latest["receiptSha256"])).fetchone()
    if added:
        node,certificate,operation,floor = added
        require(floor and len(expected_nodes)==4 and node not in expected_nodes and
                dict(nodeId=node,channelVersion=1,certificate=certificate,operation=operation,
                     closeEvidence=floor) in members, "replacement floor or backup differs")
        expected_nodes = sorted([*expected_nodes,node])
    require(isinstance(members, list) and len(expected_nodes) >= 3
            and [m["nodeId"] for m in members] == expected_nodes, "survivor set differs")
    for member in members:
        require(set(member) == {"nodeId", "channelVersion", "certificate", "operation", "closeEvidence"}
                and type(member["channelVersion"]) is int and member["channelVersion"] > 0
                and HEX.fullmatch(member["certificate"]) and HEX.fullmatch(member["closeEvidence"])
                and str(UUID(member["operation"])) == member["operation"], "invalid closure evidence")
    inventory = backup["backups"]
    names = {"control-db.dump.age"} | {
        f"{node}-{role}.tar.age" for node in expected_nodes for role in ("config", "state")
    }
    require(isinstance(inventory, dict) and set(inventory) == names
            and all(isinstance(pin, str) and HEX.fullmatch(pin) for pin in inventory.values()),
            "incomplete recovery inventory")
    require(set(restore) == {"purpose", "expires", "backupSha256", "restored", "receiptSha256"}
            and restore["backupSha256"] == digest(backup_raw)
            and restore["receiptSha256"] == latest["receiptSha256"]
            and restore["restored"] == inventory, "isolated restore report differs")
    proof = digest(canonical(dict(backup=digest(backup_raw), restore=digest(restore_raw))))
    expiry = min(stamp(backup["expires"]), stamp(restore["expires"]))
    authenticate = age_authenticator(recovery_identity)
    with retained_backups(directory, inventory) as unchanged:
        for name, expected in sorted(inventory.items()):
            verify_private_backup(directory, name, expected, authenticate=authenticate)
        unchanged(contents=True)
        saved = conn.execute("""
            INSERT INTO sv_transition.withdrawal_releases
            (digest, authorization_id, gate_version, expires_at, members, signed_backup,
             backup_signature, restored_record, restore_signature)
            SELECT %s, authorization_id, %s, %s, %s, %s, %s, %s, %s
            FROM sv_transition.membership_withdrawals
            WHERE tenant=%s AND epoch=%s AND original_commit=%s AND generation=%s
            AND receipt->>'receiptSha256'=%s AND confirmed_at IS NOT NULL
            RETURNING digest
        """, (proof, gate[0], expiry, Jsonb(members), backup_raw, backup_signature,
              restore_raw, restore_signature, tenant, epoch, original_commit_sha256,
              latest["generation"], latest["receiptSha256"])).fetchone()
        require(saved == (proof,), "withdrawal changed during backup verification")
    return proof
