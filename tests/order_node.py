"""Hosted runner only, fixture signing for production systemd supervision."""

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization as s
from five_fleet_fixed_binding import install
from node_host_boot import TRUST, admission, pin, enable, PURPOSE, canonical
from node_host_container import create
import psycopg


def call(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


if os.getuid() != 0 or os.environ.get("SV_HOSTED_ORDER") != "1":
    raise SystemExit("Hosted fixture required")
os.umask(0o022)
base = Path("/var/lib/sv-order")
source = Path(sys.argv[1])
tenant, node, epoch, profile, image, addr, port = sys.argv[2:]
home = base / "operator"
cfg = base / "config"
state = cfg / "state"
for path in (state / "journal", home / "offline", base / "bin/current", TRUST):
    path.mkdir(parents=True)
for path in (state, state / "journal"):
    os.chown(path, 1000, 1000)
(state / "journal").chmod(0o700)
for src, dst in (
    ("pilot/node.key", "node-key.pem"),
    ("pilot/public/node-cert.pem", "node-cert.pem"),
    ("pilot/ca.pem", "client-ca.pem"),
    ("node/public.key", "launch-signer.pub"),
    ("node/peer-policy.json", "state/peer-policy.json"),
    ("node/limits.json", "limits.json"),
):
    with (cfg / dst).open("xb") as output:
        if dst == "node-key.pem":
            os.fchmod(output.fileno(), 0o600)
        output.write((source / src).read_bytes())
os.chown(cfg / "node-key.pem", 1000, 1000)
(cfg / "node-key.pem").chmod(0o600)
key = Ed25519PrivateKey.generate()
password = os.urandom(24)
(home / "offline").chmod(0o700)
(home / "offline/approval.password").write_bytes(password)
(home / "offline/approval.key").write_bytes(
    key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.BestAvailableEncryption(password))
)
(TRUST / "operator.pub").write_bytes(
    key.public_key().public_bytes(s.Encoding.PEM, s.PublicFormat.SubjectPublicKeyInfo)
)
(TRUST / "operator.spki-sha256").write_text(
    hashlib.sha256(
        key.public_key().public_bytes(s.Encoding.DER, s.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
)
shutil.copytree(TRUST, cfg / "transition-approval")
build = base / "bin/current"
shutil.copy2("dist/inv-node", build / "inv-node")
(build / "Dockerfile").write_text(
    'FROM scratch\nCOPY inv-node /inv-node\nENTRYPOINT ["/inv-node"]\n'
)
agent = call("docker", "build", "-q", str(build))
prev = call("docker", "create", agent, "--help")
args = [
    "--serve",
    "--tenant",
    tenant,
    "--node",
    node,
    "--epoch",
    epoch,
    "--state",
    "/state/journal",
    "--peer-policy",
    "/state/peer-policy.json",
    "--tls-cert",
    "/config/node-cert.pem",
    "--tls-key",
    "/config/node-key.pem",
    "--client-ca",
    "/config/client-ca.pem",
    "--public-key",
    "/config/launch-signer.pub",
    "--profile",
    profile,
    "--image",
    image,
    "--executable",
    "/usr/local/bin/python3",
    "--socket",
    "/var/run/docker.sock",
    "--listen",
    "0.0.0.0:8443",
    "--limits",
    "/config/limits.json",
]
cid = create(
    name="order-node",
    hostname="order-node",
    config=str(cfg),
    address=addr,
    port=int(port),
    reference=agent,
    image=agent,
    command=args,
    previous=prev,
)
install(
    dict(
        tenant=tenant,
        epoch=epoch,
        workspace=str(base),
        nodes={"node3": dict(config=str(cfg), state=str(state), nodeId=node)},
        execution=dict(
            profileVersion=profile, imageDigest=image, executable="/usr/local/bin/python3"
        ),
    ),
    "node3",
    cid,
)
call("docker", "start", cid)
root = home / "workers/node3"
for i in range(60):
    time.sleep(1)
    if call("docker", "inspect", "-f", "{{.State.Running}}", cid) != "true":
        raise RuntimeError("node exited")
    try:
        facts, _ = pin(root, prev)
        with psycopg.connect((source / "alarm.dsn").read_text()) as conn:
            raw = canonical(admission(conn, facts))
        break
    except Exception:
        if i == 59:
            raise
enable(root, raw, key.sign(PURPOSE.encode() + b"\0" + raw))
