"""PC3 only. Derive five S15 bindings, then check or provision under the closed gate.

--bindings prints only the public workspace projection. Independent approval of
the profile baseline and of the deployment config is external to this command.
After the first renewal, --check and --apply compare that projection, installed
key material and the live channels. Recheck after interruption before reopening.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import provision_node_execution as provision
from provision_node_execution import Refused, require, unique
from inv.ids import ALPHABET
from inv.node_transport import NodeTLSClient
from node_transition_approval import TRUST, secure, digest, NODE, HEX
from node_workspace_profile_digest import fingerprint
from prepare_server_config import API_ROOT, WORKER_ROOT

SLOTS = tuple(f"node{i}" for i in range(1, 6))
PROFILE = "deploy/release/training-profile.example.json"


def load(path, private=False):
    info = secure(path).stat()
    require(path.is_file() and info.st_nlink == 1 and (not private or not info.st_mode & 0o077),
            "UNSAFE_OPERATOR_FILE")
    return path.read_bytes()


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique)


def candidate(revision):
    require(re.fullmatch("[0-9a-f]{40}", revision), "INVALID_REVISION")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args], timeout=10, stderr=subprocess.DEVNULL)
    require(git("rev-parse", "HEAD").decode().strip() == revision, "CANDIDATE_DIFFERS")
    raw = git("show", revision + ":" + PROFILE)
    require(raw == (ROOT / PROFILE).read_bytes(), "PROFILE_SOURCE_DIFFERS")
    return parse(raw)


def release(folder, revision, pin):
    raw = load(folder / "images.json")
    require(digest(raw) == pin, "RELEASE_PIN_DIFFERS")
    index = parse(raw)
    require(index["sha"] == revision, "RELEASE_DIFFERS")
    result = []
    for name in ("node", "workload"):
        label = f"reviewed-{name}-linux-amd64"
        row = index[label]
        raw = load(folder / label / "evidence.json")
        require(digest(raw) == row["evidenceSHA256"] and
                {k: v for k, v in row.items() if k not in ("run","artifact","expires","zip","files","evidenceSHA256")} == parse(raw),
                "RELEASE_EVIDENCE_DIFFERS")
        require(row["revision"] == revision and row["platform"] == "linux/amd64"
                and row["tag"] == "localhost/sv-" + name + "-candidate:" + revision
                and all(re.fullmatch("sha256:[0-9a-f]{64}", row.get(k, "")) for k in ("imageId","manifest"))
                and HEX.fullmatch(row["executable"]) and HEX.fullmatch(row["archive"].removeprefix("sha256:"))
                and (name == "node" or HEX.fullmatch(row["python"])), "INVALID_RELEASE_IMAGE")
        result.append(row)
    return result


def approved_profile(template, workload, baseline):
    # Only the ID that was independently approved can be selected. No fallback to a tag.
    require(template["images"] == ["sha256:REPLACE_WITH_APPROVED_IMAGE_DIGEST"], "PROFILE_SOURCE_DIFFERS")
    for field in ("imageId", "manifest"):
        profile = dict(template, images=[workload[field]])
        if fingerprint(dict(default=profile, destinations=[profile]*4)) == baseline:
            return profile
    raise Refused("PROFILE_BASELINE_DIFFERS")


def resource_id(scope, node, kind):
    # Stable names even before the first insert; never derive IDs from mutable capacity.
    key = f"founding-resource-v1/{scope}/{node}/{kind}".encode("ascii")
    n = int.from_bytes(hashlib.sha256(key).digest()[:16], "big")
    return "res_" + "".join(ALPHABET[(n >> shift) & 31] for shift in range(125, -1, -5))


def bindings(conn, state, executable, profile):
    t, epoch = state["tenantId"], state["epoch"]
    scope = t + "/" + epoch
    require(state["origin"] == "fleet-founding", "FOUNDING_REQUIRED")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout='5s'")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (t,))
        rows = conn.execute("""SELECT m.slot,m.node_id,m.executable_digest,f.signer_spki,m.endpoint
            FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING(operation,scope)
            JOIN sv_transition.founding_members m USING(operation,scope)
            JOIN inv.nodes n ON n.tenant_id=%s AND n.node_id=m.node_id AND n.recovery_epoch=%s
            JOIN inv.node_channels c ON (c.tenant_id,c.recovery_epoch,c.node_id)=(n.tenant_id,n.recovery_epoch,n.node_id)
            WHERE o.scope=%s AND o.operation=%s AND o.digest=%s AND o.phase='complete'
            AND c.enabled AND c.endpoint=m.endpoint AND c.certificate_not_after>clock_timestamp()
            AND n.recovery_epoch=(SELECT epoch FROM inv.control_epoch WHERE singleton)
            AND NOT EXISTS(SELECT FROM sv_transition.operations WHERE predecessor=o.operation)
            ORDER BY m.slot""", (t, epoch, scope, state["operation"], state["approvalDigest"])).fetchall()
    require(tuple(r[0] for r in rows) == SLOTS and len({r[1] for r in rows}) == 5
            and all(NODE.fullmatch(r[1]) and r[2] == executable for r in rows), "FOUNDERS_DIFFER")
    return {slot: dict(nodeId=node, resources={k: resource_id(scope, node, k) for k in ("cpu","memory")},
                       profile=profile) for slot, node, *_ in rows}, rows[0][3], {r[1]:r[4] for r in rows}


def same_setting(key, api, worker):
    if not isinstance(api, str) or not api or not isinstance(worker, list) or api not in worker:
        raise Refused(f"{key} conflict " + json.dumps({"api": api, "worker": worker}, ensure_ascii=True))


def verify_settings(api, worker, tenant, wanted):
    require(api["identity"]["tenant_id"] == worker["tenantId"] == tenant, "TENANT_DIFFERS")
    workspace = api["workspace"]
    targets = [workspace, *workspace["destinations"]]
    require(len(targets) == 5, "FIVE_TARGETS_REQUIRED")
    for row, slot in zip(targets, SLOTS):
        same_setting("profileVersion", row["profile"]["version"], [wanted[slot]["profile"]["version"]])
        require(all(row[k] == v for k,v in wanted[slot].items()), "WORKSPACE_BINDINGS_DIFFER")
        same_setting("policyVersion", row["policyVersion"], worker["renewal"]["policyVersions"])
        same_setting("profileVersion", row["profile"]["version"], worker["renewal"]["profileVersions"])
    return targets


def check_files(state_dir, config, targets, worker, signer):
    def ref(value, prefix, private):
        require(value == prefix + "/" + Path(value).name, "INVALID_SERVER_REFERENCE")
        return load(config.parent / Path(value).name, private)
    for row, prefix in [*((r, API_ROOT) for r in targets), (worker, WORKER_ROOT)]:
        for key, name in (("ca_file","ca.pem"), ("certificate_file","control-cert.pem"), ("key_file","control-key.pem")):
            private = key == "key_file"
            require(ref(row["tls"][key], prefix, private) == load(state_dir / name, private), "CONTROL_TLS_DIFFERS")
        if prefix == API_ROOT:
            require(ref(row["signingKeyFile"], prefix, True) == signer, "SIGNING_KEY_DIFFERS")


def check_limits(slot, plan):
    old, needed = plan["before"], plan["after"]
    require(old and old["protocol_max"] == 2 and old["max_concurrent"] >= 1 and
            old["max_concurrent"] == needed["max_concurrent"] and plan["confirm"] is None,
            f'{slot} requires protocol_max=2 and max_concurrent={needed["max_concurrent"]} '
            "(match the signed-off node limits, minimum 1). Provision limits separately.")


def prepare(args, conn):
    state = parse(load(args.state / "private-state.json", True))
    tenant, epoch = state["tenantId"], state["epoch"]
    from uuid import UUID
    require(all(str(UUID(x)) == x for x in (tenant, epoch)), "INVALID_SCOPE")
    scope = TRUST / "workspace-profiles" / tenant / epoch
    node, workload = release(args.images, args.revision, args.images_sha256)
    profile = approved_profile(candidate(args.revision), workload, load(scope / "baseline.sha256").decode().strip())
    wanted, pin, endpoints = bindings(conn, state, node["executable"], profile)
    signer = load(args.state / "signer-key.pem", True)
    key = ser.load_pem_private_key(signer, password=None)
    require(isinstance(key, Ed25519PrivateKey) and key.public_key().public_bytes_raw() == load(args.state / "signer.pub")
            and digest(key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)) == pin,
            "FOUNDER_SIGNER_DIFFERS")
    if args.bindings:
        return dict(bindings=wanted, tenant=tenant, epoch=epoch)
    config = Path(load(scope / "source.path").decode().strip())
    api_raw, worker_raw = load(config, True), load(config.parent / "worker.json", True)
    worker = parse(worker_raw)
    targets = verify_settings(parse(api_raw), worker, tenant, wanted)
    check_files(args.state, config, targets, worker, signer)
    journal = parse(load(args.state / "leaf-rotation-batch.json"))
    require(journal["phase"] == "finalized" and sorted(journal["stagedNodeIds"]) == sorted(endpoints),
            "FIRST_RENEWAL_INCOMPLETE")
    client = NodeTLSClient(ca_file=args.state / "ca.pem", certificate_file=args.state / "control-cert.pem",
                           key_file=args.state / "control-key.pem")
    sandbox = provision.SandboxProfile(**dict(profile, images=frozenset(profile["images"]),
                                               executables=frozenset(profile["executables"])))
    confirmed = {}

    def guard(cur, expected, report, writing):
        ch, status = expected
        require(status == "online" and ch.recovery_epoch == epoch and ch.endpoint == endpoints[ch.node_id]
                and ch.version >= 2, "RENEWED_ONLINE_NODE_REQUIRED")
        same_setting("profileVersion", report["profileVersion"], [sandbox.version])
        gate = cur.execute("SELECT kill_switch, long_run_closed FROM inv.tenant_controls WHERE tenant_id=%s"
                           + (" FOR SHARE" if writing else ""), (tenant,)).fetchone()
        require(gate and gate["kill_switch"], "DISPATCH_MUST_REMAIN_CLOSED")
        require(not gate["long_run_closed"], "long_run_closed must be false")
        if writing:
            current = cur.execute("SELECT protocol_max,max_concurrent,version FROM inv.node_execution_limits "
                                  "WHERE tenant_id=%s AND node_id=%s FOR SHARE", (tenant, ch.node_id)).fetchone()
            require(current == confirmed[ch.node_id], "LIMITS_CHANGED_CHECK_AGAIN")

    plans, jobs = {}, []
    for slot in SLOTS:
        row = wanted[slot]
        # Offer only one reviewed execution, never the machine's entire measured capacity.
        resources = dict(cpu=(row["resources"]["cpu"], sandbox.max_cpu_millis),
                         memory=(row["resources"]["memory"], sandbox.max_memory_bytes))
        plans[slot] = {}
        limits = secure(args.limits_dir / (slot + ".json"))
        for kind, options in (("limits", dict(limits=limits, profile=sandbox)), ("resources", dict(resources=resources))):
            options.update(tenant=tenant, node=row["nodeId"], client=client, guard=guard)
            plan = provision.provision(conn, **options)
            require(not plan["blocked"], "BUSY_OR_DIFFERENT_" + slot)
            plans[slot][kind] = plan
            if kind == "limits":
                check_limits(slot, plan)
                confirmed[row["nodeId"]] = plan["before"]
            elif plan["confirm"]:
                jobs.append((options, plan["confirm"]))
    confirmation = provision.digest([tenant, epoch, wanted, plans, digest(api_raw), digest(worker_raw), args.images_sha256])
    if args.apply:
        require(args.confirm == confirmation and jobs, "CHECK_AGAIN")
        for options, token in jobs:
            provision.provision(conn, **options, apply=True, confirm=token, reason="Founding execution capacity")
        return dict(applied=len(jobs), recheckRequired=True)
    return dict(ready=not jobs, confirm=confirmation if jobs else None, plans=plans)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("state", "images"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--images-sha256", required=True)
    parser.add_argument("--limits-dir", type=Path)
    parser.add_argument("--confirm")
    mode = parser.add_mutually_exclusive_group(required=True)
    for action in ("bindings", "check", "apply"):
        mode.add_argument("--" + action, action="store_true")
    args = parser.parse_args()
    try:
        require(bool(args.limits_dir) != args.bindings and bool(args.confirm) == args.apply, "INVALID_ARGUMENTS")
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
            print(json.dumps(prepare(args, conn), sort_keys=True))
    except Refused as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"Founding execution refused ({type(exc).__name__}). Recheck inputs and current state.")


if __name__ == "__main__":
    main()
