"""Read-only install checks for the packaged fixed fleet, before taking any stop grant."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import shutil
import time

from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from node_transition_approval import digest, require, secure

DOMAIN = b"saintvision/fleet-install-check/v1\0"
SPACE = 64 * 1024 * 1024


def utc(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(instant.tzinfo is not None, "missing fleet time zone")
    return instant.timestamp()


def budget(count, remaining, *, initial=False):
    from peer_policy_phase import MIN_EXPIRY_SECONDS, CLOCK_SKEW_SECONDS
    from node_renewal_stop import TTL
    require(1 <= remaining <= count <= 5, "invalid fleet size")
    # The offline three-host bridge has no stop windows on its first rollout.
    step = 15 if count == 3 else TTL + 25
    return MIN_EXPIRY_SECONDS + CLOCK_SKEW_SECONDS + remaining * step + (15 if initial else 0)


def check_time(expiry, count, remaining, *, initial=False):
    require(utc(expiry) - time.time() > budget(count, remaining, initial=initial),
            "insufficient fleet installation window")


def capacity(*paths):
    for path in paths:
        require(shutil.disk_usage(path).free >= SPACE, "insufficient publication space")


def challenge(nonce, proposal):
    return digest(DOMAIN + bytes.fromhex(nonce) + bytes.fromhex(proposal))


def inspect_install(args, worker, runtime):
    import peer_policy_phase as phase
    from node_fixed_host import inspect_target, observe
    root = args.worker_root
    host, _ = inspect_target(root)
    capacity(root, Path(host["configSource"]), Path(host["stateSource"]))
    runtime.require_idle_adoption(root)
    raw = worker._regular(args.bundle / "rotation.json")
    validated = worker.validate_bundle(args.bundle, root, installed=False)
    m, files = validated["manifest"], validated["files"]
    require(phase.strict(raw) == m, "proposal changed during inspection")
    for kind in ("overlap", "final"):
        phase.validate_policy(files["peer-policy-" + kind + ".json"], m, kind, before_write=True)
    proof = observe(root, challenge(args.nonce, digest(raw)))
    phase.match_floor(proof, m, "current")
    return proof


def sign(key, body):
    import peer_policy_phase as phase
    return dict(body=body, signature=key.sign(DOMAIN + phase.canonical(body)).hex())


def checked(document, public, kind):
    import peer_policy_phase as phase
    body = document["body"]
    public.verify(bytes.fromhex(document["signature"]), DOMAIN + phase.canonical(body))
    require(body["kind"] == kind and -2 <= time.time() - body["issued"] <=
            (60 if kind == "install" else 600), "stale fleet check")
    return body


def before_install(args, worker):
    import peer_policy_phase as phase
    require(args.fleet_check is not None, "whole fleet check required")
    raw = worker._regular(args.bundle / "rotation.json")
    proposal = phase.strict(raw)
    cert = x509.load_pem_x509_certificate(worker._regular(args.bundle / "control-cert.pem"))
    grant = checked(phase.strict(worker._regular(args.fleet_check)), cert.public_key(), "install")
    require(grant["proposal"] == digest(raw), "fleet check differs")
    check_time(proposal["overlapExpiresAt"], grant["count"], grant["remaining"])


def verify_all(pilot, path, state, batch, bundles, folder, nonce):
    import psycopg
    from inv.node_channels import ChannelProof
    from node_work_preflight import check_pending_work
    phase = pilot.peer_phase
    capacity(path)
    require({p.name for p in secure(folder).iterdir()} == {n + ".json" for n in bundles},
            "missing or extra inspection")
    client = pilot.NodeTLSClient(**pilot.tls(path))
    with psycopg.connect(state["adminDSN"]) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='5s'")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
        check_pending_work(conn, state["tenantId"], list(bundles))
        for node, (raw, m, files) in bundles.items():
            proof = phase.strict(secure(folder / (node + ".json")).read_bytes())
            scope = dict(tenantId=state["tenantId"], nodeId=node, recoveryEpoch=state["epoch"])
            phase.verify_floor(proof, files["previous-node-cert.pem"], scope,
                               nonce=challenge(nonce, digest(raw)))
            phase.match_floor(proof, m, "current")
            version, pin, until, enabled, endpoint = pilot._channel_row(conn, state, pilot.node_by_id(state, node))
            require(enabled and version == m["currentChannelVersion"] and pin == m["currentNodeCertificateSHA256"]
                    and until.timestamp() > utc(batch["overlapExpiresAt"]), "current channel unavailable")
            channel = ChannelProof(state["tenantId"], node, state["epoch"], version, endpoint, pin)
            request = {"nonce": secrets.token_hex(32)}
            start = time.time()
            reply = client.probe(channel, request)
            finish = time.time()
            db_time = conn.execute("SELECT clock_timestamp()").fetchone()[0].timestamp()
            times = [start, finish, db_time, utc(reply["observedAt"])]
            require(all(reply[k] == v for k, v in {**scope, **request}.items())
                    and max(times) - min(times) <= 2, "fleet clock or heartbeat differs")
        check_pending_work(conn, state["tenantId"], list(bundles))


def run(args):
    import lan_pilot as pilot
    path = secure(args.state)
    state = pilot.load(path)
    raw, batch, bundles = pilot._batch_material(secure(args.bundle))
    journal = pilot._load_batch_journal(path)
    pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=args.bundle)
    roster = {n["nodeId"] for n in pilot.active_configured_nodes(state)}
    staged = set(journal["stagedNodeIds"])
    require(set(bundles) == roster and staged < roster and journal["phase"] in ("prepared", "staging"),
            "fleet journal differs")
    count, remaining = len(roster), len(roster - staged)
    check_time(batch["overlapExpiresAt"], count, remaining, initial=not args.node)
    key = load_pem_private_key(secure(path/"control-key.pem").read_bytes(), None)
    if args.node:
        passed = checked(pilot.peer_phase.strict(secure(args.checked).read_bytes()), key.public_key(), "fleet")
        require(passed["batch"] == digest(raw) and args.node in roster - staged, "wrong installation scope")
        return sign(key, dict(kind="install", issued=time.time(), proposal=digest(bundles[args.node][0]),
                              count=count, remaining=remaining))
    require(not staged, "already staged fleet requires original check")
    verify_all(pilot, path, state, batch, bundles, args.proofs, args.nonce)
    check_time(batch["overlapExpiresAt"], count, remaining, initial=True)
    return sign(key, dict(kind="fleet", issued=time.time(), batch=digest(raw)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    for name in ("state", "bundle", "proofs", "checked"):
        parser.add_argument("--" + name, type=Path, required=name in ("state", "bundle"))
    parser.add_argument("--node")
    parser.add_argument("--nonce")
    print(json.dumps(run(parser)))
