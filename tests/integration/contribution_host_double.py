"""Substitute the privileged Docker host on a runner. Keep the real Go server, DB and signatures."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import select
import subprocess
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_contribution_approval as approval
import node_contribution_enrollment as command
import node_created_start as created
import node_fixed_files as files
import node_fixed_runtime as runtime
import node_host_container as container
import node_host_boot as boot
import node_overlap_authorization as overlap
import node_fixed_backup as backup
from node_signed_layout import canonical
from node_transition_approval import digest
from test_node_contribution_enrollment import pin


def host_double(a, cid, tmp, monkeypatch):
    old, root, config = (tmp / name for name in ("old", "next", "config"))
    for folder in (old, root, config / "transition-layout", config / "state/journal"):
        folder.mkdir(parents=True)
    f = a.node
    trust = tmp / "trust"
    operator = Ed25519PrivateKey.generate()
    pin(trust, "operator", operator)
    (trust / "operator.person-id").write_text(str(uuid4()))
    voters = [(str(uuid4()), Ed25519PrivateKey.generate()) for _ in range(2)]
    for person, key in voters:
        pin(trust / "overlap-approvers" / person, "approver", key)
    for module in (command, approval, created, overlap, backup):
        monkeypatch.setattr(module, "secure", lambda path: path)
    verify = approval.verify
    for module in (command, approval):
        monkeypatch.setattr(module, "verify", lambda *args: verify(*args, trust))
    monkeypatch.setattr(command, "TRUST", trust)
    monkeypatch.setattr(command, "SOURCE", tmp)
    source = tmp / cid
    source.mkdir()
    prev = dict(tenant=a.e.tenant, epoch=a.e.epoch, node=a.e.node, generation=1, workerRoot=str(old),
                configSource=str(config), stateSource=str(config / "state"), container="a"*64,
                expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                purpose="saintvision/node-fixed-host-target/v4")
    layout = dict(purpose="saintvision/node-nonroot-bind-layout/v1", socket={}, image="fixture",
                  **{k: prev[k] for k in ("tenant", "node", "epoch")})
    prev["layout"] = digest(canonical(layout))
    (config / "transition-layout/layout.json").write_bytes(canonical(layout))
    (config / "transition-layout/layout.sig").write_bytes(operator.sign(approval.message(layout["purpose"], layout)))
    prior = dict(Id="a"*64, Image="fixture", Config={"Cmd": ["--serve"]}, running=True)
    target = dict(Id="b"*64, Image="fixture", Config={"Cmd": ["--serve", "--storage-policy",
                  "/config/storage-by-cert"]}, HostConfig={}, Mounts=[], status="created", running=False,
                  restarting=False)
    monkeypatch.setattr(command, "inspect_target", lambda p: (prev, prior) if p == old else
                        (approval.load(root / "fixed-host.json"), target))
    monkeypatch.setattr(command, "inspect_projection", lambda c: (prior if c == prior["Id"] else target, None))
    # Use the actual official pause checks against an inactive disposable unit.
    unit = tmp / container.UNIT
    monkeypatch.setattr(boot, "UNIT_PATH", unit)
    monkeypatch.setattr(boot, "unit", lambda p: str(p).encode())
    unit.write_bytes(boot.unit(old))
    (old / "boot-paused").write_bytes(b"maintenance")
    def system_path(path):
        if str(path) == "/run/systemd/system":
            return tmp
        if str(path) == "/etc/systemd/system":
            return tmp
        return Path(path)
    monkeypatch.setattr(container, "Path", system_path)
    result = SimpleNamespace(returncode=0, stdout="LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled")
    monkeypatch.setattr(container, "subprocess", SimpleNamespace(run=lambda *args, **kwargs: result))
    monkeypatch.setattr(command, "docker", lambda *args: "" if args[0] == "ps" else "fixture")
    monkeypatch.setattr(command, "create", lambda **kwargs: target["Id"])
    monkeypatch.setattr(command, "snapshot", lambda *args, **kwargs: {"journal": "fixture"})
    monkeypatch.setattr(command, "read", lambda *args: f.server_files["certificate_file"].read_bytes())
    monkeypatch.setattr(command, "validate", lambda *args, **kwargs: layout)
    monkeypatch.setattr(command, "policy_directory", lambda path: None)
    monkeypatch.setattr(command, "replace", lambda path, value, *args: path.write_bytes(value))
    monkeypatch.setattr(runtime, "require_idle_adoption", lambda p: None)
    monkeypatch.setattr(container, "start_paused", lambda p, cid, action, check: (check(), action("start", cid)))
    policy = tmp / "storage-policy.json"
    original = list(f.daemon.args)
    original[original.index("--listen") + 1] = urlsplit(f.endpoint).netloc

    def paths(host, prior_root, storage):
        if storage["inode"] != source.lstat().st_ino:
            raise ValueError("folder changed")
        return config, config / "state", root

    def run(args):
        f.daemon = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        assert select.select([f.daemon.stdout], [], [], 10)[0] and f.daemon.stdout.readline()

    def action(verb, cid):
        assert cid == prior["Id"]
        if verb == "stop":
            f.daemon.terminate()
            f.daemon.communicate(timeout=12)
            prior["running"] = False
        else:
            run(original)
            prior["running"] = True

    def stopped(cid):
        assert not (prior if cid == prior["Id"] else target)["running"]

    def publish(host, doc, version, fingerprint):
        policy.write_bytes(files.storage_policy(doc, version, fingerprint))
        policy.chmod(0o600)

    def start(path, grant, signature, *, revalidate):
        doc = approval.load(grant)
        created.verify_enrollment(root, doc, revalidate)
        if not target["running"]:
            run([*original, "--storage-policy", str(policy)])
            target.update(running=True, status="running")
        created.record(root / "initial-created-start.done", canonical({k: v for k, v in doc.items() if k != "expires"}))

    def sign():
        plan = approval.proposal(root / "proposal.json")
        created.record(root / "issuer.json", canonical(approval.sign(plan, operator)))
        for index, (person, key) in enumerate(voters, 1):
            created.record(root / f"vote{index}.json", canonical(approval.sign(plan, key, person)))

    monkeypatch.setattr(command, "paths", paths)
    monkeypatch.setattr(command, "stopped", stopped)
    monkeypatch.setattr(runtime, "docker_action", action)
    monkeypatch.setattr(files, "publish_storage_policy", publish)
    monkeypatch.setattr(created, "start", start)
    return SimpleNamespace(root=root, previous_root=old, contribution=cid, source=source, sign=sign,
                           running=lambda: prior["running"])
