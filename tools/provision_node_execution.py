"""Installation operator: compare live node capabilities or capacity before provisioning."""
import argparse
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "services/control-plane/src")]
from inv.errors import DomainError
from inv.node_channels import proof
from inv.node_transport import NodeTLSClient
from inv.sandbox import SandboxProfile
from inv.tooling import NodePrincipal
from saintvision.ids import new_id


class Refused(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Refused(code)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def installer(cur, tenant, apply):
    if not apply:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    cur.execute("SET LOCAL lock_timeout='5s'")
    row = cur.execute("""SELECT session_user AS actor FROM pg_roles
        WHERE rolname=session_user AND current_user=session_user AND rolsuper""").fetchone()
    require(row, "INSTALLER_REQUIRED")
    cur.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    return row["actor"]


def channel(cur, identity, lock):
    share = " FOR SHARE" if lock else ""
    epoch = cur.execute("SELECT epoch FROM inv.control_epoch WHERE singleton" + share).fetchone()
    node = cur.execute("SELECT recovery_epoch,status FROM inv.nodes WHERE tenant_id=%s AND node_id=%s"
                       + (" FOR UPDATE" if lock else ""), identity).fetchone()
    row = cur.execute("""SELECT * FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s
        AND enabled AND certificate_not_after>clock_timestamp()""" + share, identity).fetchone()
    require(epoch and node and row and epoch["epoch"] == node["recovery_epoch"] == row["recovery_epoch"],
            "CURRENT_CHANNEL_REQUIRED")
    return proof(row), node["status"]


def busy(cur, identity):
    return cur.execute("""SELECT EXISTS(
      SELECT FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
        WHERE r.tenant_id=%(t)s AND r.node_id=%(n)s AND l.released_at IS NULL
      UNION ALL SELECT FROM inv.execution_deliveries WHERE tenant_id=%(t)s AND node_id=%(n)s
        AND phase IN ('queued','uncertain')
      UNION ALL SELECT FROM inv.execution_sessions WHERE tenant_id=%(t)s AND node_id=%(n)s
        AND node_state<>'stopped'
      UNION ALL SELECT FROM inv.tool_claims c JOIN inv.runs r USING(tenant_id,run_id)
        WHERE c.tenant_id=%(t)s AND c.node_id=%(n)s AND r.state NOT IN ('succeeded','failed','cancelled')
      UNION ALL SELECT FROM inv.node_renewal_fences WHERE tenant_id=%(t)s AND node_id=%(n)s
        AND phase IN ('waiting','restarting')) AS busy""", dict(t=identity[0], n=identity[1])).fetchone()["busy"]


def audit(cur, actor, identity, kind, reason, plan):
    cur.execute("SET LOCAL ROLE inv_app")
    cur.execute("""INSERT INTO public.audit_events(event_id,occurred_at,tenant_id,actor_type,actor_id,
        action,outcome,target_type,target_id,detail)
        VALUES(%s,clock_timestamp(),%s,'system',%s,%s,'allow','node',%s,%s::jsonb)""",
        (new_id("audit_event"), identity[0], actor, "node.provision." + kind, identity[1],
         json.dumps(dict(reason=reason.strip(), **plan))))
    cur.execute("RESET ROLE")


def unique(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), "DUPLICATE_KEY")
    return value


def server_profile(path, tenant, node):
    """Use the target's effective API defaults, including flat destinations."""
    def parse(data):
        return SandboxProfile(**dict(data, images=frozenset(data["images"]),
                                     executables=frozenset(data["executables"])))

    explicit = parse(json.loads(path.read_bytes(), object_pairs_hook=unique)) if path else None
    config = os.environ.get("INV_API_CONFIG")
    if not config:
        require(explicit, "SERVER_PROFILE_REQUIRED")
        return explicit
    data = json.loads(Path(config).read_bytes(), object_pairs_hook=unique)
    require(data["identity"]["tenant_id"] == tenant, "PROFILE_TENANT_DIFFERS")
    workspace = data["workspace"]
    targets = [item for item in [workspace, *workspace.get("destinations", [])]
               if item["nodeId"] == node]
    require(len(targets) == 1, "UNIQUE_NODE_PROFILE_REQUIRED")
    profile = parse(targets[0]["profile"])
    require(not explicit or explicit == profile, "SERVER_PROFILE_DIFFERS")
    return profile


def compare_size(profile, report):
    require(profile and profile.version == report["profileVersion"], "SERVER_PROFILE_REQUIRED_OR_DIFFERS")
    cpu = report["limits"]["maxCpuMillisPerExecution"]
    memory = report["limits"]["maxMemoryBytesPerExecution"]
    require(profile.max_cpu_millis <= cpu and profile.max_memory_bytes <= memory,
            f"PROFILE_EXCEEDS_NODE server={profile.max_cpu_millis}mCPU/{profile.max_memory_bytes}B "
            f"node={cpu}mCPU/{memory}B")
    return dict(serverCpuMillis=profile.max_cpu_millis, serverMemoryBytes=profile.max_memory_bytes,
                nodeCpuMillis=cpu, nodeMemoryBytes=memory)


def limits_plan(path, report):
    settings = json.loads(path.read_bytes(), object_pairs_hook=unique)
    keys = []
    for key in settings.pop("renewalPublicKeys"):
        if key["state"] == "revoked":
            continue
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key["publicKey"], validate=True))
        der = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        keys.append(dict(keyId=hashlib.sha256(der).hexdigest()[:16], state=key["state"]))
    settings.pop("adoptOnlyImages", None)
    require(settings.pop("protocols") == report["protocols"] == [1, 2]
            and digest(settings) == digest(report["limits"])
            and sorted(keys, key=digest) == sorted(report["renewalKeys"], key=digest)
            and any(k["state"] == "active" for k in keys), "LIVE_LIMITS_DIFFER")
    return dict(protocol_max=2, max_concurrent=settings["maxConcurrent"])


def capacity_sample(client, channel, deadline):
    """Only an explicit snapshot HTTP 429 permits another read, never a write."""
    for delay in (0.0, 0.2, 0.4):
        if delay:
            if time.monotonic() + delay >= deadline:
                break
            time.sleep(delay)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            require(delay, "STALE")
            break
        nonce = secrets.token_hex(32)
        try:
            return nonce, client.resource_snapshot(channel, {"nonce": nonce}, timeout=remaining)
        except DomainError as exc:
            if (exc.code, exc.status, exc.retryable) != ("NODE-0050", 503, True):
                raise
    raise Refused("NODE_OBSERVATION_BUSY")


def provision(conn, tenant, node, client, *, limits=None, profile=None, resources=None, apply=False, confirm=None,
              reason=None, guard=None):
    tenant = str(UUID(str(tenant)))
    NodePrincipal(tenant, node)
    identity = tenant, node
    require((limits is None) != (resources is None), "ONE_ACTION_REQUIRED")
    require(conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE, "FRESH_CONNECTION_REQUIRED")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        installer(cur, tenant, False)
        expected = channel(cur, identity, False)
    # No DB locks or open transactions during the mutually authenticated challenge.
    start = time.monotonic()
    ch = expected[0]
    if limits:
        nonce = secrets.token_hex(32)
        report = client.capabilities(ch, nonce)
    else:
        nonce, report = capacity_sample(client, ch, start + 10)
    require((report["nonce"], report["tenantId"], report["nodeId"], report["recoveryEpoch"])
            == (nonce, tenant, node, ch.recovery_epoch), "OBSERVATION_DIFFERS")
    lock = " FOR UPDATE" if apply else ""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        actor = installer(cur, tenant, apply)
        if guard is not None:
            guard(cur, expected, report, apply)
        require(channel(cur, identity, apply) == expected, "CHANNEL_CHANGED")
        blocked = busy(cur, identity)
        if limits:
            kind = "limits"
            after = limits_plan(limits, report)
            size = compare_size(profile, report)
            old = cur.execute("""SELECT protocol_max,max_concurrent,version FROM inv.node_execution_limits
                WHERE tenant_id=%s AND node_id=%s""" + lock, identity).fetchone()
            change = not old or any(old[k] != v for k, v in after.items())
            blocked |= any(report["active"].values())
            evidence = report["limits"], sorted(report["renewalKeys"], key=digest)
            before = old
        else:
            kind = "resources"
            require(set(resources) == {"cpu", "memory"} and len({v[0] for v in resources.values()}) == 2
                    and all(re.fullmatch(r"res_[0-9A-HJKMNP-TV-Z]{26}", v[0]) for v in resources.values()),
                    "RESOURCE_IDS_REQUIRED")
            evidence = dict(cpu=report["cpuCapacityMillis"], memory=report["memoryCapacityBytes"])
            require(report["cpuBusyMillis"] <= evidence["cpu"] and report["memoryAvailableBytes"] <= evidence["memory"],
                    "INVALID_CAPACITY")
            after = {k: v[1] for k, v in resources.items()}
            require(all(type(v) is int and 0 < v <= evidence[k] for k, v in after.items()), "ABOVE_CAPACITY")
            old = cur.execute("""SELECT resource_id,kind,capacity,offered FROM inv.resources
                WHERE tenant_id=%s AND node_id=%s AND kind IN ('cpu','memory') ORDER BY resource_id"""
                + lock, identity).fetchall()
            before = [{k: r[k] for k in ("kind", "capacity", "offered")} for r in old]
            change = not old
            blocked |= bool(old) and (len(old) != 2 or {r["kind"] for r in old} != set(resources)
                or any((r["resource_id"], r["capacity"]) != resources[r["kind"]] or
                       r["offered"] != r["capacity"] for r in old))
        now = cur.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        observed = datetime.fromisoformat(report["observedAt"].replace("Z", "+00:00"))
        require(time.monotonic() - start <= 10 and abs((now - observed).total_seconds()) <= 15, "STALE")
        plan = dict(before=before, after=after, blocked=blocked, existing=bool(old))
        if resources:
            plan["observedCapacity"] = evidence
        else:
            plan["executionSize"] = size
        token = digest([expected, report["profileVersion"], evidence, resources, old, plan])[:24]
        if not apply:
            return dict(plan, confirm=token if change and not blocked else None)
        require(reason and reason.isprintable() and 1 <= len(reason.strip()) <= 300, "REASON_REQUIRED")
        require(not blocked, "BUSY_OR_EXISTING")
        if not change:
            return dict(plan, applied=False)
        require(confirm == token, "CHECK_AGAIN")
        if limits:
            cur.execute("""INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)
                VALUES(%s,%s,2,%s,%s) ON CONFLICT(tenant_id,node_id) DO UPDATE SET protocol_max=2,
                max_concurrent=excluded.max_concurrent,version=inv.node_execution_limits.version+1,
                changed_at=clock_timestamp(),changed_by=excluded.changed_by""", (*identity, after["max_concurrent"], actor))
        else:
            for key, (rid, amount) in resources.items():
                cur.execute("""INSERT INTO inv.resources(tenant_id,node_id,resource_id,kind,capacity,offered)
                    VALUES(%s,%s,%s,%s,%s,%s)""", (*identity, rid, key, amount, amount))
        audit(cur, actor, identity, kind, reason, plan)
        return dict(plan, applied=True)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused("INVALID_INPUT")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    for arg in ("tenant", "node", "ca", "cert", "key"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--limits", type=Path)
    parser.add_argument("--profile", type=Path, help="Server profile JSON for --limits before INV_API_CONFIG exists")
    for arg in ("cpu", "memory"):
        parser.add_argument("--" + arg + "-id")
        parser.add_argument("--" + arg, type=int)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--reason")
    try:
        a = parser.parse_args(argv)
        values = (a.cpu_id, a.cpu, a.memory_id, a.memory)
        require(all(x is None for x in values) if a.limits else all(values), "INVALID_INPUT")
        resources = None if a.limits else dict(cpu=(a.cpu_id, a.cpu), memory=(a.memory_id, a.memory))
        require(a.limits or not a.profile, "INVALID_INPUT")
        profile = server_profile(a.profile, a.tenant, a.node) if a.limits else None
        client = NodeTLSClient(ca_file=a.ca, certificate_file=a.cert, key_file=Path(a.key))
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
            result = provision(conn, a.tenant, a.node, client, limits=a.limits, profile=profile, resources=resources,
                               apply=a.apply, confirm=a.confirm, reason=a.reason)
        print(json.dumps(result))
        return int(result["blocked"])
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
    except Exception:
        print('{"refused":"CHECK_CONNECTION_AND_INPUT"}')
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
