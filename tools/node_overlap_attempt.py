"""Durable CP admission for one device, called while holding the membership fence."""
from datetime import datetime, timezone

from node_overlap_authorization import authorized, check_time, attempt_record_sha256, utc
from node_transition_approval import digest, require


def require_unfinished(conn, tenant, epoch, node, version, certificate):
    closed = conn.execute("""SELECT 1 FROM sv_transition.closed_node_steps c
        JOIN sv_transition.operations o USING(operation) WHERE o.scope=%s AND c.node_id=%s
        AND c.channel_version=%s AND c.certificate_sha256=%s""",
        (tenant+"/"+epoch,node,version,certificate)).fetchone()
    require(closed is None, "device already closed")


def admit(conn, raw, signature, trust, *, node, tenant, epoch, origin, tip, members,
          observed_state):
    grant, _ = authorized(raw, signature, trust)
    now = datetime.now(timezone.utc)
    require((grant["nodeId"], grant["tenant"], grant["epoch"], grant["originalCommitSha256"],
             grant["withdrawalTip"]) == (node, tenant, epoch, origin, tip)
            and members.get(node) == grant["channelVersion"], "device or current membership differs")
    check_time(grant, utc(grant["certificateNotAfter"]), now)
    key = grant["attemptId"]
    prior = grant["supersedes"]
    parent = prior["attemptId"] if prior else None
    if prior:
        row = conn.execute("""SELECT grant_bytes,signatures,archive_sha,superseded_by
            FROM sv_transition.overlap_attempts WHERE attempt_id=%s AND node_id=%s AND tenant=%s
            AND epoch=%s AND original_commit=%s AND tip IS NOT DISTINCT FROM %s FOR UPDATE NOWAIT""",
            (parent,node,tenant,epoch,origin,tip)).fetchone()
        require(row and row[2:] == (None,None), "parent missing, settled or already superseded")
        old, sig = bytes(row[0]), bytes(row[1])
        before, _ = authorized(old,sig,trust)
        require(now >= utc(before["expiresAt"]) and before["attemptId"] == parent
                and attempt_record_sha256(old,sig) == prior["recordSha256"]
                and observed_state == prior["hostStateSha256"], "predecessor or observation differs")
        conn.execute("UPDATE sv_transition.overlap_attempts SET superseded_by=%s WHERE attempt_id=%s",
                     (key,parent))
    conn.execute("""INSERT INTO sv_transition.overlap_attempts
        (attempt_id,tenant,epoch,node_id,original_commit,tip,grant_sha,grant_bytes,signatures,predecessor)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (key,tenant,epoch,node,origin,tip,digest(raw),raw,signature,parent))



def resume_live(conn, grant, raw, signature):
    """Reacquire the unchanged attempt without issuing another grant or extending its life."""
    row = conn.execute("""SELECT grant_bytes,signatures,archive_sha FROM sv_transition.overlap_attempts
        WHERE attempt_id=%s AND superseded_by IS NULL FOR UPDATE NOWAIT""",(grant["attemptId"],)).fetchone()
    require(row and bytes(row[0]) == raw and bytes(row[1]) == signature and row[2] is None,
            "no matching unfinished attempt")
    check_time(grant,utc(grant["certificateNotAfter"]),datetime.now(timezone.utc))
