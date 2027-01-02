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


def budget(count, remaining, *, initial=False, closure=False):
    from peer_policy_phase import MIN_EXPIRY_SECONDS, CLOCK_SKEW_SECONDS
    from node_renewal_stop import TTL
    require(1 <= remaining <= count <= 5, "invalid fleet size")
    # The offline three-host bridge has no stop windows on its first rollout.
    step = 15 if closure and count == 3 else TTL + 25
    return MIN_EXPIRY_SECONDS + CLOCK_SKEW_SECONDS + remaining * step + (15 if initial else 0)


def check_time(expiry, count, remaining, *, initial=False, closure=False):
    require(utc(expiry) - time.time() > budget(count, remaining, initial=initial, closure=closure),
            "insufficient fleet installation window")


def before_prepare(args, count):
    # Reject a short window even before acquiring the pilot writer lock.
    closure = getattr(args, "bridge_kind", None) == "closure"
    initial = budget(count, count, initial=True, closure=closure)
    require(args.overlap_seconds > initial and args.leaf_valid_seconds > args.overlap_seconds,
            "insufficient requested fleet installation window")
    if args.output.exists():
        import peer_policy_phase as phase
        check_time(phase.strict((args.output / "batch.json").read_bytes())["overlapExpiresAt"],
                   count, count, initial=True, closure=closure)


def capacity(*paths):
    for path in paths:
        require(shutil.disk_usage(path).free >= SPACE, "insufficient publication space")


def challenge(nonce, proposal):
    return digest(DOMAIN + bytes.fromhex(nonce) + bytes.fromhex(proposal))


def inspect_source(args, runtime):
    from node_fixed_host import inspect_target, observe
    root = args.worker_root
    host, _ = inspect_target(root)
    capacity(root, Path(host["configSource"]), Path(host["stateSource"]))
    runtime.require_idle_adoption(root)
    return observe(root, source_nonce(args.nonce))


def source_nonce(nonce):
    return digest(DOMAIN + b"source\0" + bytes.fromhex(nonce))


def inspect_install(args, worker, runtime):
    import peer_policy_phase as phase
    from node_fixed_host import inspect_target, observe
    root = args.worker_root
    host, _ = inspect_target(root)
    capacity(root, Path(host["configSource"]), Path(host["stateSource"]))
    runtime.require_idle_adoption(root)
    raw = worker._regular(args.bundle / "rotation.json")
    import fixed_worker_plain_rotation as rotation
    record = rotation._record(root)
    installed = bool(record and record["rotationId"] == phase.strict(raw)["rotationId"])
    interrupted = installed and record["phase"] in ("installing", "installed")
    validated = worker.validate_bundle(args.bundle, root, installed=None if interrupted else installed)
    if record and not installed:
        worker._finalized_successor(root, record, validated, now=datetime.now(timezone.utc))
    m, files = validated["manifest"], validated["files"]
    require(phase.strict(raw) == m, "proposal changed during inspection")
    for kind in ("overlap", "final"):
        phase.validate_policy(files["peer-policy-" + kind + ".json"], m, kind, before_write=True)
    prior = runtime.prior_observation(root, "install", m, files, digest(raw)) if interrupted else None
    proof = observe(root, challenge(args.nonce, digest(raw)), prior=prior)
    phase.match_floor(proof, m, "overlap" if installed and not interrupted else "current")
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
    check_time(proposal["overlapExpiresAt"], grant["count"], grant["remaining"], closure=grant["closure"])


def probe(conn, client, scope, version, endpoint, pin, offsets):
    from inv.contracts import catalog
    from inv.node_channels import ChannelProof
    # Validate the full schema before timing per-message checks and transport.
    catalog()
    channel = ChannelProof(scope["tenantId"], scope["nodeId"], scope["recoveryEpoch"], version, endpoint, pin)
    request = {"nonce": secrets.token_hex(32)}
    start = time.time()
    reply = client.probe(channel, request)
    finish = time.time()
    db_time = conn.execute("SELECT clock_timestamp()").fetchone()[0].timestamp()
    observed = utc(reply["observedAt"])
    offsets.extend((observed - finish, observed - start, db_time - finish))

    require(all(reply[k] == v for k, v in {**scope, **request}.items())
            and max(offsets) - min(offsets) <= 2, "fleet clock or heartbeat differs")


def check_sources(pilot, args, state, active):
    """Before creating a prepared batch, verify the live source cohort."""
    capacity(args.state)
    nonce = args.peer_floor_nonce
    require(pilot.peer_phase.HEX.fullmatch(nonce or ""), "missing source challenge")
    args.peer_floor_nonce = source_nonce(nonce)
    client = pilot.NodeTLSClient(**pilot.tls(args.state))
    offsets = [0.0]
    with pilot.psycopg.connect(state["adminDSN"]) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='5s'")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
        for node in active:
            version, pin, until, enabled, endpoint = pilot._channel_row(conn, state, node)
            require(enabled and until.timestamp() > time.time() + args.overlap_seconds,
                    "current leaf too short for overlap")
            scope = dict(tenantId=state["tenantId"], nodeId=node["nodeId"], recoveryEpoch=state["epoch"])
            probe(conn, client, scope, version, endpoint, pin, offsets)


def verify_all(pilot, path, state, batch, bundles, folder, nonce, staged):
    import psycopg
    from node_work_preflight import check_pending_work
    phase = pilot.peer_phase
    capacity(path)
    require({p.name for p in secure(folder).iterdir()} == {n + ".json" for n in bundles},
            "missing or extra inspection")
    offsets = [0.0]
    client = pilot.NodeTLSClient(**pilot.tls(path))
    with psycopg.connect(state["adminDSN"]) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='5s'")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
        check_pending_work(conn, state["tenantId"], list(bundles))
        for node, (raw, m, files) in bundles.items():
            proof = phase.strict(secure(folder / (node + ".json")).read_bytes())
            scope = dict(tenantId=state["tenantId"], nodeId=node, recoveryEpoch=state["epoch"])
            prior = node not in staged
            phase.verify_floor(proof, files["previous-node-cert.pem" if prior else "node-cert.pem"], scope,
                               nonce=challenge(nonce, digest(raw)))
            phase.match_floor(proof, m, "current" if prior else "overlap")
            version, pin, until, enabled, endpoint = pilot._channel_row(conn, state, pilot.node_by_id(state, node))
            require(enabled and version == m["currentChannelVersion" if prior else "targetChannelVersion"]
                    and pin == m["currentNodeCertificateSHA256" if prior else "nextNodeCertificateSHA256"]
                    and until.timestamp() > utc(batch["overlapExpiresAt"]), "current channel unavailable")
            probe(conn, client, scope, version, endpoint, pin, offsets)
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
    if any(getattr(args, name, None) is not None for name in
           ("departure", "revocations", "installation_login", "stopped_node")):
        from node_departure_session import departure_connection
        args.command = "fleet-preflight"
        require(getattr(args, "departure", None) and getattr(args, "revocations", None), "incomplete departure evidence")
        with pilot.leaf_writer(path / "leaf-rotation.lock"), departure_connection(args, state, journal, bundles, pilot) as conn:
            require(pilot.load(path) == state and pilot._load_batch_journal(path) == journal,
                    "installation changed during preflight")
            pilot._authorized_installation(conn, args, path, state, journal, raw, batch, bundles, roster)
        bundles = {node: bundles[node] for node in roster}
        staged &= roster
    require(set(bundles) == roster and staged < roster and journal["phase"] in ("prepared", "staging"),
            "fleet journal differs")
    count, remaining = len(roster), len(roster - staged)
    closure = False
    if count == 3:
        with pilot.psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            closure = conn.execute(
                "SELECT EXISTS(SELECT FROM sv_transition.successor_batches "
                "WHERE candidate_digest=%s AND kind='closure' AND phase='accepted')",
                (digest(raw),)).fetchone() == (True,)
    check_time(batch["overlapExpiresAt"], count, remaining, initial=not args.node, closure=closure)
    key = load_pem_private_key(secure(path/"control-key.pem").read_bytes(), None)
    if args.node:
        passed = checked(pilot.peer_phase.strict(secure(args.checked).read_bytes()), key.public_key(), "fleet")
        require(passed["batch"] == digest(raw) and args.node in roster - staged, "wrong installation scope")
        return sign(key, dict(kind="install", issued=time.time(), proposal=digest(bundles[args.node][0]),
                              count=count, remaining=remaining, closure=closure))
    verify_all(pilot, path, state, batch, bundles, args.proofs, args.nonce, staged)
    check_time(batch["overlapExpiresAt"], count, remaining, initial=True, closure=closure)
    return sign(key, dict(kind="fleet", issued=time.time(), batch=digest(raw)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    for name in ("state", "bundle", "proofs", "checked", "departure", "revocations"):
        parser.add_argument("--" + name, type=Path, required=name in ("state", "bundle"))
    parser.add_argument("--installation-login", type=Path)
    parser.add_argument("--stopped-node")
    parser.add_argument("--node")
    parser.add_argument("--nonce")
    print(json.dumps(run(parser.parse_args())))
