"""Accept an independently verified restore for the current post-withdrawal fleet."""
import hashlib
import json
import subprocess
from uuid import UUID

from psycopg.types.json import Jsonb

from node_departure_receipt import canonical, digest, read_chain, stamp
from node_fixed_backup import retained_backups, signed_document, verify_private_backup
from node_finalization_release import age_authenticator
from node_transition_approval import HEX, TRUST, require, secure, unique

BACKUP = "saintvision/post-withdrawal-backup/v1"
RESTORE = "saintvision/post-withdrawal-restore/v1"
# The restore signer also names the independent restore tool's own output and its time.
TOOL_RESTORE = "saintvision/post-withdrawal-restore/v2"
DATABASE = "control-db.dump.age"


def plaintext_digest(identity):
    """Return an authenticator which also keeps the digest of the decrypted database archive."""
    authenticate, found = age_authenticator(identity), {}

    def check(name, stream):
        if name != DATABASE:
            return authenticate(name, stream)
        with subprocess.Popen(["/usr/bin/age", "--decrypt", "--identity", str(secure(identity))], stdin=stream,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}) as process:
            found[name] = hashlib.file_digest(process.stdout, "sha256").hexdigest()
        require(process.returncode == 0, "backup ciphertext authentication failed")
    return check, found


def check_tool_result(conn, restore, manifest_raw, result_raw, *, tenant, withdrawal, now):
    """Compare the restore tool's output with this database. Return the archive digest it restored."""
    require(digest(manifest_raw) == restore["manifestSha256"] and digest(result_raw) == restore["resultSha256"],
            "signed restore names another tool result")
    manifest, result = (json.loads(raw, object_pairs_hook=unique) for raw in (manifest_raw, result_raw))
    passed = ("pinConfirmed", "contentMatched", "databasePropertiesMatched", "ownerAclMatched", "rowCountsMatched",
              "sequencesMatched", "rebind", "removed")
    require(all(result.get(name) is True for name in passed) and result["network"] == "none"
            and result["manifestSha256"] == digest(manifest_raw)
            and result["archiveSha256"] == manifest["archiveSha256"] and result["revision"] == manifest["revision"],
            "independent restore did not verify this backup")
    current = conn.execute("""SELECT d.oid::bigint,s.system_identifier::text,(SELECT version_num FROM public.alembic_version)
        FROM pg_database d,pg_control_system() s WHERE d.datname=current_database()""").fetchone()
    require((manifest["sourceOid"], manifest["operational"]["systemIdentifier"], manifest["revision"]) == current,
            "restored backup belongs to another database")
    # Withdrawals are immutable, so an equal count of this database means the backup holds the latest one.
    rows, = conn.execute("SELECT count(*) FROM sv_transition.membership_withdrawals").fetchone()
    saved = [count for schema, name, count in manifest["inventory"]["tables"]
             if (schema, name) == ("sv_transition", "membership_withdrawals")]
    require(saved == [rows], "restored backup predates the withdrawal")
    confirmed, = conn.execute("""SELECT confirmed_at FROM sv_transition.membership_withdrawals
        WHERE tenant=%s AND receipt->>'receiptSha256'=%s""", (tenant, withdrawal["receiptSha256"])).fetchone()
    restored = stamp(restore["restoredAt"])
    require(result["restoredAt"] == restore["restoredAt"] and confirmed < restored <= now,
            "restore time is outside this withdrawal")
    return manifest["archiveSha256"]


def check_live_members(conn, members, *, tenant, epoch, floor=None):
    """Every signed member names its current channel and the completed close of that channel."""
    for member in members:
        live = conn.execute("""SELECT version,certificate_sha256 FROM inv.node_channels WHERE tenant_id=%s
            AND node_id=%s AND recovery_epoch=%s AND enabled""", (tenant, member["nodeId"], epoch)).fetchone()
        require(live == (member["channelVersion"], member["certificate"]), "restore evidence names another channel")
        if member["nodeId"] == floor:
            continue  # a replacement before its first renewal is proved by its registration instead
        require(conn.execute("""SELECT 1 FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o
            USING(operation) WHERE s.operation=%s AND s.node_id=%s AND s.channel_version=%s AND s.certificate_sha256=%s
            AND s.evidence_digest=%s AND o.scope=%s AND o.phase='complete'""",
            (member["operation"], member["nodeId"], member["channelVersion"], member["certificate"],
             member["closeEvidence"], str(tenant)+"/"+str(epoch))).fetchone(), "completed close required for every survivor")


def record_verified_restore(conn, *, tenant, epoch, original_commit_sha256,
                            directory, recovery_identity, backup_raw, backup_signature,
                            restore_raw, restore_signature, tool_result=None):
    """Record evidence while the existing closed assignment gate is locked.

    ``tool_result`` is the manifest and the output of the independent restore tool. The operator
    command always supplies it.
    """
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
    restore = signed_document(restore_raw, restore_signature, TOOL_RESTORE if tool_result else RESTORE,
                              restore_trust, at=now)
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
    registered = None
    if added:
        node,certificate,operation,floor = added
        renewed = conn.execute("SELECT version>1 FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                               (tenant,node)).fetchone() == (True,)
        registered = None if renewed else node
        # After its first renewal the replacement is proved by a completed close, like every survivor.
        require(floor and (renewed or
                dict(nodeId=node,channelVersion=1,certificate=certificate,operation=operation,
                     closeEvidence=floor) in members) and len(expected_nodes)==4 and node not in expected_nodes, "replacement floor or backup differs")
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
            | ({"manifestSha256", "resultSha256", "restoredAt"} if tool_result else set())
            and restore["backupSha256"] == digest(backup_raw)
            and restore["receiptSha256"] == latest["receiptSha256"]
            and restore["restored"] == inventory, "isolated restore report differs")
    proof = digest(canonical(dict(backup=digest(backup_raw), restore=digest(restore_raw))))
    expiry = min(stamp(backup["expires"]), stamp(restore["expires"]))
    authenticate, found = age_authenticator(recovery_identity), None
    if tool_result:
        archive = check_tool_result(conn, restore, *tool_result, tenant=tenant, withdrawal=latest, now=now)
        check_live_members(conn, members, tenant=tenant, epoch=epoch, floor=registered)
        authenticate, found = plaintext_digest(recovery_identity)
    with retained_backups(directory, inventory) as unchanged:
        for name, expected in sorted(inventory.items()):
            verify_private_backup(directory, name, expected, authenticate=authenticate)
        unchanged(contents=True)
        require(found is None or found == {DATABASE: archive}, "encrypted backup differs from the restored archive")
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
