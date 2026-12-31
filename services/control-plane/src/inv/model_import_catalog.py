"""PC3 catalogue preconditions for a fixed, non-executable linear model."""

import hashlib
from sqlalchemy import text

from .errors import DomainError
from .model_manifest import manifest_copy

WEIGHTS = b"[2,1]"
DIGEST = hashlib.sha256(WEIGHTS).hexdigest()


def require(condition, reason):
    if not condition:
        raise DomainError("MODEL-0005", reason)


def catalogue(engine, tenant, owner, project, roots, model, version):
    replicas = []
    require(1 <= len(roots) <= 4 and len({r.node_id for r in roots}) == len(roots),
            "Configure one to four distinct worker roots")
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('inv.tenant_id', :t, true)"), {"t": tenant})
        for root in sorted(roots, key=lambda r: r.node_id):
            args = {"t": tenant, "c": root.contribution_id}
            folder = conn.execute(text("""
                SELECT registered_by_user_id, node_id, version FROM public.storage_contributions
                WHERE tenant_id=:t AND contribution_id=:c AND status='active'
                  AND normalized_path='/contribution' AND mode='read_only'
            """), args).mappings().one_or_none()
            require(folder and folder["node_id"] == root.node_id
                    and folder["version"] == root.contribution_version,
                    "Active read-only contribution and current root version required")
            require(folder["registered_by_user_id"] == owner,
                    "All contributions must belong to the importing business user")
            rows = conn.execute(text("""
                SELECT location_id, version, ready, checksum_sha256, byte_size, project_id,
                       relative_path, verified_at FROM public.data_locations
                WHERE tenant_id=:t AND contribution_id=:c
            """), args).mappings().all()
            require(rows and all(r["project_id"] == project for r in rows),
                    "Every catalogue entry must belong to this project")
            items = [r for r in rows if r["relative_path"] == "data.bin"]
            require(len(items) == 1 and items[0]["ready"] and items[0]["verified_at"]
                    and items[0]["byte_size"] == len(WEIGHTS)
                    and items[0]["checksum_sha256"] == DIGEST,
                    "NB-57 verified five-byte data.bin baseline required")
            checks = conn.execute(text("""
                SELECT healthy, reachable, sampled_count, mismatch_count, detail,
                       checked_at BETWEEN clock_timestamp()-interval '7 days' AND clock_timestamp() AS recent
                FROM public.storage_checks WHERE tenant_id=:t AND contribution_id=:c
                ORDER BY checked_at DESC FETCH FIRST 1 ROW WITH TIES
            """), args).mappings().all()
            require(checks and all(r["recent"] and r["healthy"] and r["reachable"]
                    and r["sampled_count"] > 0 and r["mismatch_count"] == 0
                    and isinstance(r["detail"], dict) and not r["detail"].get("unverifiable")
                    for r in checks), "Healthy verified storage check within seven days required")
            replicas.append(dict(shardIndex=0, locationId=items[0]["location_id"],
                                 locationVersion=items[0]["version"], nodeId=root.node_id,
                                 state="verified"))
    return manifest_copy(dict(
        modelId=model, version=version, format="json-linear-v1", totalBytes=len(WEIGHTS),
        contentHash=DIGEST, shards=[dict(index=0, offset=0, byteLength=len(WEIGHTS), sha256=DIGEST)],
        replicas=replicas, runtimeCompatibility=[dict(adapter="python-files", version="1",
                                                     modes=["single-node"])],
        licensePolicy="local-test-only", classification="internal", encryption="none", keyRef=None,
    ))
