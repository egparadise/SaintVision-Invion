"""Cohort-wide renewal stages for the isolated five-device run."""
import json
import os
import subprocess
import fleet_child
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from five_fleet_measurements import continuity, measure
from five_fleet_regular_cycle import RegularCycle, publish_json


def publish_control_view(home, workspace):
    # The fixture client has the same control key used by every renewal.
    # Publish only the public CA chain and client certificate from the real CP journal.
    current = workspace / "control" / "current"
    for source, destination in (("ca.pem", "ca.pem"), ("control-cert.pem", "cert.pem")):
        data = (home / "state" / source).read_bytes()
        with NamedTemporaryFile(dir=current, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.replace(temp, current / destination)
        finally:
            temp.unlink(missing_ok=True)


def standalone_preflight(request):
    from node_work_preflight import before_regular_batch

    home = Path(request["workspace"]) / "operator"
    continuity(request, home / "state")
    channels, previous = measure(request)
    if (request["schemaVersion"] != "node-five-fleet-stage-input:1"
            or set(channels) != {f"node{i}" for i in range(1, 6)}
            or request["previousNodes"] != previous or request["extra"]["nodeSlot"] != "node2"):
        raise ValueError("CPU preflight requires the current five-device cohort")
    state = json.loads((home / "state" / "private-state.json").read_bytes())
    if (state["tenantId"], state["epoch"], state["adminDSN"]) != (
            request["tenant"], request["epoch"], request["database"]["dsn"]):
        raise ValueError("CPU preflight scope differs from persistent fleet")
    before_regular_batch(state, [channel.node_id for channel in channels.values()])
    return {"schemaVersion": "node-five-fleet-cpu-output:1", "status": "PREFLIGHT_OK"}


def run(request):
    stage = request["command"]
    if stage == "five-rerenew-preflight":
        return standalone_preflight(request)
    admission = {"three-renew": (2, 3), "four-renew": (4, 4),
                 "five-renew": (6, 5), "five-rerenew": (7, 5)}
    index, count = admission[stage]
    if request["schemaVersion"] != "node-five-fleet-stage-input:1" or request["stageIndex"] != index:
        raise ValueError("unexpected renewal input")
    workspace = Path(request["workspace"])
    home = workspace / "operator"
    continuity(request, home / "state")
    channels, old_nodes = measure(request)
    if len(channels) != count or old_nodes != request["previousNodes"]:
        raise ValueError("previous stage does not match current device state")
    installed = home / "normal"
    extra = request.get("extra") or {}
    busy = extra.get("negativeCpuBusy") is True
    round_name = "busy-refusal" if busy else stage
    cycle = RegularCycle(
        pilot=installed / "tools" / "lan_pilot.py",
        worker=installed / "deploy" / "lan" / "worker_leaf_rotation.py",
        state=home / "state", output=home / "rounds" / round_name,
        bundle=home / "batches" / stage,
        worker_roots={channel.node_id: home / "workers" / slot for slot, channel in channels.items()})
    # Addition handover has already prepared the first exact enlarged batch.
    if stage == "three-renew":
        from five_fleet_commands import FleetCommands
        from five_fleet_regular_cycle import checked_json
        commands = FleetCommands(workspace, installed/"tools", Path(request["repository"])/"tools/node_transition.py")
        def observe(slot, nonce):
            proof = checked_json(cycle.worker, "observe-floor", "--worker-root", home/"workers"/slot, "--nonce", nonce)
            return channels[slot].node_id, proof
        commands.close_three(home/"approvals"/"initial", observe)
    if stage in ("three-renew", "five-rerenew"):
        csr = {channel.node_id: home / "initial-delivery" / slot / "request.pem"
               for slot, channel in channels.items()}
        authority = {key: home / "authority" / name for key, name in (
            ("ca-key","issuer.key"), ("ca-key-password-file","issuer.password"),
            ("ca-chain","ca.pem"), ("revocations","revocations.json"))}
        grant = home / "approvals" / "initial"
        closure = (grant / "approval.json", grant / "approval.sig") if stage == "three-renew" else None
        if busy:
            if stage != "five-rerenew" or cycle.bundle.exists():
                raise ValueError("unexpected busy refusal state")
            args = cycle.preparation_args(csr, authority)
            proc = fleet_child.run("prepare-leaf-rotation-batch", expected=1, argv=
                [sys.executable, str(Path(__file__).with_name("five_fleet_cpu_boundary.py")),
                 "--expect-busy", str(cycle.pilot), "--state", str(cycle.state),
                 "prepare-leaf-rotation-batch", *map(str, args)],
                stdin=subprocess.DEVNULL, timeout=180, check=False)
            if proc.returncode != 1 or cycle.bundle.exists():
                raise ValueError("ordinary renewal did not refuse outstanding work")
            raise SystemExit(1)
        cpu_start = extra.get("cpuStart") if stage == "five-rerenew" else None
        if cpu_start is not None:
            # Keep the scoped input private and stable across the detached CPU process
            # and subsequent verification. The harness uses a fresh directory per call.
            publish_json(workspace / "cpu" / "renewal-context.json", request)
        cycle.prepare(csr, authority, closure=closure, cpu_start=cpu_start)
    if stage == "five-renew" and extra.get("replacement"):
        from fixed_renewal_interruptions import Scenario
        from five_fleet_regular_cycle import checked_json
        from five_fleet_stop import publication
        device = Scenario(request,"node5",cycle.bundle,cycle.output)
        version = device.channel_version()
        spec = json.loads((device.bundle / "rotation.json").read_bytes())
        assert version + 1 == spec["targetChannelVersion"]
        assert not (device.root / "first-fixed-finalized.json").exists()
        def install_once():
            return checked_json(cycle.worker,"install","--worker-root",device.root,"--bundle",device.bundle)
        receipt = publication(cycle, request, device.identity, "install", install_once, lambda row: row)
        assert receipt["installedNodeCertificateSHA256"] == spec["nextNodeCertificateSHA256"]
        proof = device.floor()
        assert proof["peerPolicySHA256"] == spec["overlapPeerPolicySHA256"]
        assert device.channel_version() == version
        device.verify_preserved()
        return {"scope":"first-install-only","receipt":True}
    cycle.settle(request)
    if stage == "five-renew" and extra.get("survivorProbe"):
        return {"case":"expiry-probe" if extra.get("expiryProbe") else "replacement-sequence" if extra.get("replacement") else "survivor-release", "result":"PASS"}
    publish_control_view(home, workspace)
    continuity(request, home / "state")
    _, nodes = measure(request)
    return {"schemaVersion": "node-five-fleet-stage-output:1", "stage": stage, "status": "PASS", "nodes": nodes}


if __name__ == "__main__":
    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    try:
        result = run(request)
        publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), result)
    except Exception as exc:
        print(f"Renewal stage failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(2) from None
