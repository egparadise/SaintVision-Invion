"""Compare preserved registrations with the immutable, signed founding preimage."""
import hashlib
import json


def check(condition, message):
    if not condition:
        raise ValueError(message)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def snapshot(conn, tenant, *, legacy=False):
    # Hash PostgreSQL's own representation. Avoid a lossy float round trip.
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    conn.execute("SET LOCAL DateStyle='ISO, YMD'")
    query = """
        SELECT n.node_id,to_jsonb(n)::text,to_jsonb(c)::text,
          coalesce((SELECT jsonb_agg(a ORDER BY a.version)::text FROM inv.node_channel_audit a
                    WHERE a.tenant_id=n.tenant_id AND a.node_id=n.node_id),'[]')
        FROM inv.nodes n LEFT JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=%s
    """
    if legacy:
        query += """ AND EXISTS (SELECT 1 FROM sv_transition.legacy_registrations l
                    WHERE (l.tenant,l.node_id)=(n.tenant_id,n.node_id))"""
    return conn.execute(query+" ORDER BY n.node_id COLLATE \"C\"", (tenant,)).fetchall()


def pins(rows):
    return [dict(id=key, node=sha(node), channel=sha(channel) if channel else None, audit=sha(audit))
            for key, node, channel, audit in rows]


def verified_legacy_ids(conn, tenant, epoch):
    if not conn.execute("SELECT to_regclass('sv_transition.legacy_registrations')").fetchone()[0]:
        return set()
    scope = f"{tenant}/{epoch}"
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    base = conn.execute("""
        SELECT f.operation::text, f.approval, o.digest FROM sv_transition.fleet_foundings f
        JOIN sv_transition.operations o USING(operation,scope) WHERE f.scope=%s AND f.kind='begin'
    """, (scope,)).fetchone()
    old = conn.execute("""
        SELECT node_id,node_row::text,channel_row::text,channel_audit_digest,
               channel_closed_version,operation::text,epoch::text,search_digest,provenance_digest
        FROM sv_transition.legacy_registrations WHERE tenant=%s ORDER BY node_id COLLATE "C"
    """, (tenant,)).fetchall()
    if not base and not old:
        return set()
    check(base and old and hashlib.sha256(bytes(base[1])).hexdigest() == base[2], "founding ledger differs")
    doc = json.loads(bytes(base[1]))
    check((doc["operation"],doc["tenant"],doc["epoch"]) == (base[0],str(tenant),str(epoch)),
          "founding scope differs")
    live = snapshot(conn, tenant, legacy=True)
    check(len(old) == len(doc["legacy"]) == len(live), "legacy count differs")
    for record, (key, node, channel, audit), expected in zip(old, live, doc["legacy"]):
        identity, original, before, history, closed, op, generation, search, proof = record
        check((identity,original,op,generation,search,proof) ==
              (key,node,base[0],str(epoch),doc["searchDigest"],doc["provenanceDigest"]),
              "retired node differs")
        check(expected == dict(id=key,node=sha(original),channel=sha(before) if before else None,audit=history),
              "unsigned retired registration")
        if closed is None:
            check(before == channel and (not channel or json.loads(channel)["enabled"] is False),
                  "inactive channel changed")
        else:
            prior = json.loads(before)
            check(prior["enabled"] is True and closed == prior["version"]+1
                  and json.loads(channel) == dict(prior, enabled=False, version=closed),
                  "closed channel changed")
            # Rebuild the exact sorted JSONB aggregate without the single revocation.
            audit, last = conn.execute("""
                SELECT coalesce(jsonb_agg(a ORDER BY version) FILTER (WHERE version<>%s)::text,'[]'),
                       count(*) FILTER (WHERE version=%s AND action='revoke' AND certificate_sha256=%s)
                FROM inv.node_channel_audit a WHERE tenant_id=%s AND node_id=%s
            """, (closed,closed,prior["certificate_sha256"],tenant,key)).fetchone()
            check(last == 1, "revocation audit differs")
        check(sha(audit) == history, "channel history differs")
    ids = {row[0] for row in old}
    check(conn.execute("""
        SELECT FROM inv.resources WHERE tenant_id=%s AND node_id=ANY(%s) AND offered<>0
        UNION ALL SELECT FROM inv.project_nodes WHERE tenant_id=%s AND node_id=ANY(%s) AND enabled LIMIT 1
    """,(tenant,sorted(ids),tenant,sorted(ids))).fetchone() is None, "retired capacity or assignment active")
    return ids
