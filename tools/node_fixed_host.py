"""Verify the signed host binding before and after observing a non-root node."""
from pathlib import Path
import os
import stat
import subprocess

from node_fixed_backup import signed_document
from node_signed_layout import inspect_projection, validate, verify_credential_directory
from node_transition_approval import HEX, TRUST, digest, require, secure

PURPOSE = "saintvision/node-fixed-host-target/v4"
FIELDS = {"purpose","expires","node","tenant","epoch","generation","workerRoot","container","layout",
          "configSource","stateSource","configObject","stateObject","executable"}


def marked(root):
    # A damaged or dangling fixed binding must still select the rejecting fixed path.
    return any(os.path.lexists(root / name) for name in ("fixed-host.json","fixed-host.sig"))


def object_id(directory, uid):
    secure(directory.parent)
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022, "signed source must be a directory")
    return [info.st_dev, info.st_ino]


def inspect_target(root, trust=TRUST):
    secure(root)
    raw = secure(root/"fixed-host.json").read_bytes()
    binding = signed_document(raw, secure(root/"fixed-host.sig").read_bytes(), PURPOSE, trust)
    require(set(binding) == FIELDS and binding["workerRoot"] == str(root)
            and HEX.fullmatch(binding["executable"]), "signed host binding differs")
    config = Path(binding["configSource"])
    state = Path(binding["stateSource"])
    require(object_id(config,0) == binding["configObject"] and object_id(state,1000) == binding["stateObject"],
            "configured source identity changed; signed relocation required")
    approval = secure(config/"transition-layout"/"layout.json").read_bytes()
    require(digest(approval) == binding["layout"], "installed layout digest differs")
    signature = secure(config/"transition-layout"/"layout.sig").read_bytes()
    entry, gid = inspect_projection(binding["container"])
    layout = validate(approval, signature, trust, node=binding["node"], tenant=binding["tenant"],
                      epoch=binding["epoch"], generation=binding["generation"], container=entry, socket_gid=gid)
    require(layout["configSource"] == str(config) and layout["stateSource"] == str(state),
            "signed mount sources differ from the host binding")
    verify_credential_directory(layout)
    return binding, entry


def observe(root, nonce, trust=TRUST):
    import peer_policy_phase as phase

    require(isinstance(nonce,str) and HEX.fullmatch(nonce), "fresh floor nonce required")
    binding, entry = inspect_target(root, trust)
    require(entry["running"] is True and entry["restarting"] is False and entry["status"] == "running",
            "fixed serving process is unavailable")
    cert_path = secure(Path(binding["configSource"])/"node-cert.pem")
    cert = cert_path.read_bytes()
    args = ["exec",binding["container"],"/inv-node","--observe-peer-policy-floor",
            "--fixed-layout-generation",str(binding["generation"]),"--tenant",binding["tenant"],
            "--node",binding["node"],"--epoch",binding["epoch"],"--state","/state/journal",
            "--peer-policy","/state/peer-policy.json","--tls-cert","/config/node-cert.pem",
            "--tls-key","/config/node-key.pem","--peer-floor-nonce",nonce]
    result = subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock",*args],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=15, env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent"})
    require(result.returncode == 0 and 0 < len(result.stdout) <= 65536, "fixed floor observation failed")
    proof = phase.strict(result.stdout)
    scope = {"tenantId":binding["tenant"],"nodeId":binding["node"],"epoch":binding["epoch"]}
    phase.verify_floor(proof,cert,scope,nonce=nonce)
    require(proof["servingPID"] == 1 and proof["journalUID"] == 1000
            and proof["servingExecutableSHA256"] == binding["executable"], "fixed process evidence differs")
    require((binding,entry) == inspect_target(root,trust) and cert == secure(cert_path).read_bytes(),
            "fixed process or custody changed during observation")
    return proof


def dispatch(args):
    if args.command == "observe-floor":
        return observe(args.worker_root,args.nonce)
    raise ValueError("unsupported signed fixed layout operation")
