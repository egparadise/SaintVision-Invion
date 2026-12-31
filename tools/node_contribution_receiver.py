"""Pinned forced command. The same stdin protocol is used on a co-located node."""
from pathlib import Path
import os
import secrets
import signal
import sys
from dataclasses import dataclass
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_private_key

import node_contribution_enrollment as host
import node_contribution_history as history
import node_contribution_wire as wire
from node_contribution_approval import STAGE, load, proposal, verify_installed, canonical
from node_fixed_files import read
from node_fixed_host import inspect_target
from node_fixed_runtime import exclusive, expected_floor, journal_floor, stable_context
from node_host_container import boot_lock, require_paused, stopped
from node_transition_approval import TRUST, digest, require, secure

COMMAND = "contribution-fixed"


@dataclass(frozen=True)
class Channel:
    tenant_id: str
    node_id: str
    recovery_epoch: str
    version: int
    endpoint: str
    certificate_sha256: str


def record(path, data):
    from node_created_start import record as publish
    publish(path, data)


class Device:
    def __init__(self, stage, action, session, source, sink, key, control):
        self.stage, self.action, self.session = stage, action, session
        self.operation = stage["operation"]
        self.stage_hash = digest(canonical(stage))
        self.target = self.stage_hash
        self.source, self.sink, self.key, self.control = source, sink, key, control
        self.used = False

    def permit(self, operation, container):
        require(not self.used, "permit already requested")
        self.used = True
        grant = wire.challenge(wire.challenge_scope(self.stage, operation, container, self.target, self.session))
        wire.send(self.sink, wire.signed(self.key, "query", grant.request))
        grant.consume(wire.receive(self.source), wire.Control(self.control))
        grant.before_stop(container)

    def device_registration(self, binding, contribution, *, checking, restoring):
        site = self.stage["scope"]
        require(all(binding[k] == site[k] for k in ("tenant", "node", "epoch"))
                and (restoring or site["contribution"] == contribution), "unexpected device")
        channel = self.stage["channel"]
        proof = Channel(**channel)
        return proof if restoring else (self.stage["registration"], proof, "pending")

    def device_history(self, old, channel, root, *, copy, partial):
        site, anchor = self.stage["scope"], self.stage["closure"]
        require(old["container"] == anchor["previous"] and channel == self.stage["channel"]
                and old["workerRoot"] == site["previousRoot"] and str(root) == site["workerRoot"],
                "different predecessor")
        files, target = history.inventory(Path(old["workerRoot"])), history.inventory(root)
        require(all(files.get(k) == v for k, v in target.items()), "foreign history")
        layout = root / "previous.json"
        if not layout.exists():
            layout = Path(old["configSource"]) / "transition-layout/layout.json"
        context = stable_context(dict(host=canonical(old), layout=history.regular(layout)))
        require(digest(canonical(context)) == anchor["context"]
                and digest(files[history.LEAF]) == anchor["journal"]
                and digest(files[history.ARCHIVES + "/" + anchor["rotation"] + ".json"]) == anchor["evidence"],
                "unconfirmed device history")
        first = history.decode(files[history.FIRST])
        require(all(first[k] == site[k] for k in ("tenant", "epoch", "node"))
                and any(name.startswith(history.ARCHIVES + "/") and digest(data) == first["result"]
                        and history.decode(data)["journal"]["proposalDigest"] == first["proposal"]
                        and history.decode(data)["journal"]["targetChannelVersion"] == first["version"]
                        for name, data in files.items()), "first publication differs")
        for name in ("node-cert.pem", "ca.pem", "peer-policy.json"):
            require(digest(read(old, name)) == anchor["material"][name], "different credential")
        require(journal_floor(old) == expected_floor(read(old, "peer-policy.json")), "wrong peer floor")
        if copy:
            history.preserve(root, files)
        elif not partial:
            require(target == files, "incomplete history")
        return {k: anchor[k] for k in ("journal", "retirement", "attestation")} | {
            "inventory": digest(canonical({k: digest(v) for k,v in files.items()}))}


def completed(device, root, plan):
    verify_installed(root, plan["start"])
    require(load(root / "initial-created-start.done") == {k:v for k,v in plan["start"].items() if k != "expires"},
            "missing completion")
    binding, entry = inspect_target(root)
    require(binding == plan["host"] and entry["running"] and not entry["restarting"], "not running")
    stopped(plan["previousHost"]["container"])
    host.recheck(device, plan, checking=True)
    return dict(stage="awaiting-sample", receipt=wire.signed(device.key, "installed", wire.receipt(plan)))


def apply(device, root, prior, bundle):
    action = device.action
    site = device.stage["scope"]
    if action == "check":
        require(not any(os.path.lexists(root/name) for name in ("boot-isolated", "boot-retired")),
                "isolated device")
    else:
        require_paused(prior)
    terminal = root / "restored.json"
    if os.path.lexists(terminal):
        require(action == "status", "already restored")
        result = load(terminal)
        old, entry = inspect_target(prior)
        require(old["container"] == device.stage["closure"]["previous"] and entry["running"]
                and result["operation"] == device.operation, "restore not confirmed")
        return dict(stage=result["stage"])
    require(action == "cancel" or not os.path.lexists(root / "cancelled.json"), "cancellation pending")
    path = root / "proposal.json"
    plan = proposal(path) if os.path.lexists(path) else None
    if action == "prepare":
        require(not plan, "query status before retry")
        with boot_lock(prior):
            plan = host.prepare(device, SimpleNamespace(root=root, previous_root=prior,
                                                      contribution=site["contribution"]))
        wire.check_plan(plan, device.stage)
        return dict(stage="prepared", proposal=plan)
    if not plan and action in ("cancel", "status"):
        if not os.path.lexists(root/"intent.json"):
            old, entry = inspect_target(prior)
            require(old["container"] == device.stage["closure"]["previous"] and entry["running"]
                    and not any(os.path.lexists(root/name) for name in
                                ("decision.json", "idle.json", "fixed-host.json", "initial-created-start.json")),
                    "unconfirmed prior state")
            return dict(stage="cancelled" if action == "cancel" else "not-prepared")
        if action == "status":
            return dict(stage="interrupted")
        return dict(stage=host.cancel_incomplete(device, root, prior, site["contribution"]))
    require(plan, "missing prepared replacement")
    wire.check_plan(plan, device.stage)
    device.target = digest(canonical(plan))
    done = os.path.lexists(root / "initial-created-start.done")
    if action == "status" and not done:
        require(not os.path.lexists(root / "rollback.json"), "rolled back")
        if os.path.lexists(root / "decision.json"):
            require(load(root / "decision.json")["action"] == "install", "cancelled")
            return dict(stage="incomplete", proposal=plan)
        return dict(stage="prepared", proposal=plan)
    if action in ("status", "check"):
        return completed(device, root, plan)
    require(not done, "completed operation cannot be reused")
    if action == "cancel":
        require(not os.path.lexists(root / "decision.json") or load(root/"decision.json")["action"] == "cancel",
                "installation already chosen")
        return dict(stage=host.restore(device, root, plan, cancel=True))
    require(wire.votes(bundle) == plan, "approval differs from local measurement")
    for name, value in (("issuer", bundle["issuer"]), ("vote1", bundle["votes"][0]), ("vote2", bundle["votes"][1])):
        record(root/(name+".json"), canonical(value))
    decided = os.path.lexists(root / "decision.json")
    if action == "rollback":
        require(decided, "cancel before installation")
        with boot_lock(root):
            require_paused(root)
            return dict(stage=host.restore(device, root, plan, cancel=False))
    require((action == "install" and not decided) or (action == "resume" and decided),
            "use status and explicit resume")
    if action == "resume" and os.path.lexists(root / "initial-created-start.json"):
        require(host.inspect_projection(plan["host"]["container"])[0]["status"] != "exited",
                "failed start requires inspection and rollback")
    with boot_lock(prior):
        host.install(device, root, plan, bundle["issuer"])
    return completed(device, root, plan)


def serve(site, source, sink):
    require(set(site) == set(wire.FIELDS) | {"controlCertificate"}, "bad installed site")
    root, prior = (secure(Path(site[k])) for k in ("workerRoot","previousRoot"))
    require(root != prior and host.ID.fullmatch(site["contribution"]), "bad installed scope")
    control = x509.load_pem_x509_certificate(secure(Path(site["controlCertificate"])).read_bytes()).public_key()
    session = secrets.token_hex(32)
    wire.send(sink, {"session":session})
    request = wire.checked(control, "command", wire.receive(source))
    require(set(request) == {"session","action","stage","bundle"} and request["session"] == session
            and request["action"] in wire.ACTIONS, "unknown command or reused session")
    stage = wire.votes(request["stage"])
    require(stage["purpose"] == STAGE and stage["scope"] == wire.scope(site)
            and stage["registration"]["registered_by_user_id"] == site["owner"], "wrong enrollment")
    action = request["action"]
    require((request["bundle"] is not None) == (action in ("install","resume","rollback")), "wrong payload")
    with host.exclusive(root), exclusive(prior/"leaf-rotation.lock"), exclusive(root/"leaf-rotation.lock"):
        old = load(prior/"fixed-host.json")
        require(old["container"] == stage["closure"]["previous"] and old["workerRoot"] == str(prior)
                and all(old[k] == site[k] for k in ("tenant","node","epoch")), "wrong installed node")
        key = load_pem_private_key(read(old,"node-key.pem"),password=None)
        cert = x509.load_pem_x509_certificate(read(old,"node-cert.pem"))
        require(cert.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) == key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
                and digest(read(old,"node-cert.pem")) == stage["closure"]["material"]["node-cert.pem"],
                "unexpected leaf")
        record(root/"contribution-stage.json", canonical(request["stage"]))
        device = Device(stage, action, session, source, sink, key, control)
        result = apply(device, root, prior, request["bundle"])
        if result["stage"] in ("cancelled", "rolled-back"):
            record(root/"restored.json", canonical(dict(operation=device.operation, stage=result["stage"])))
        wire.send(sink, wire.signed(key, "result", dict(session=session, action=action,
                                                       operation=device.operation, result=result)))


if __name__ == "__main__":
    try:
        require(os.geteuid() == 0 and os.environ.get("SSH_ORIGINAL_COMMAND") == COMMAND, "forced command required")
        os.umask(0o077)
        signal.alarm(150)
        serve(history.decode(history.regular(TRUST/"contribution-worker.json")), sys.stdin.buffer, sys.stdout.buffer)
    except Exception as exc:
        sys.exit("Contribution refused (" + type(exc).__name__ + ").")
