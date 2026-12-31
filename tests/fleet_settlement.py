"""Settlement on a fresh rehearsal login outside the command's measure/exchange loop."""


def settle_on_new_connection(conn, grant, raw, signature, manifest, files, observe):
    from node_overlap_command import record_settlement

    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (manifest["tenantId"],))
    return record_settlement(conn, grant, raw, signature, manifest, files, observe)
