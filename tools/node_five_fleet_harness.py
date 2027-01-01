"""Disposable five-device Node CA harness with externally supplied stage commands.

Stage commands are argv arrays, never shell snippets. Every command receives
NODE_FIVE_FLEET_INPUT and NODE_FIVE_FLEET_OUTPUT and must write the documented
JSON output. The default is deliberately unimplemented and fails closed.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import Any
from uuid import uuid4


SCHEMA_INPUT = "node-five-fleet-stage-input:1"
SCHEMA_OUTPUT = "node-five-fleet-stage-output:1"
SCHEMA_CPU_INPUT = "node-five-fleet-cpu-input:1"
SCHEMA_CPU = "node-five-fleet-cpu-output:1"
HEX = re.compile(r"[0-9a-f]{64}\Z")
SLOTS = ("node1", "node2", "node3", "node4", "node5")
INITIAL_ACTIVE = frozenset({"node2", "node3", "node4"})
ALL_ACTIVE = frozenset(SLOTS)


@dataclass(frozen=True)
class Stage:
    name: str
    active: frozenset[str]
    renew: bool = False
    addition: str | None = None


STAGES = (
    Stage("three-transition", INITIAL_ACTIVE, renew=True),
    Stage("three-renew", INITIAL_ACTIVE, renew=True),
    Stage("add-pc1", frozenset({"node1", "node2", "node3", "node4"}), addition="node1"),
    Stage("four-renew", frozenset({"node1", "node2", "node3", "node4"}), renew=True),
    Stage("add-pc5", ALL_ACTIVE, addition="node5"),
    Stage("five-renew", ALL_ACTIVE, renew=True),
    Stage("five-rerenew", ALL_ACTIVE, renew=True),
    Stage("reject-old-certificates", ALL_ACTIVE),
)
COMMAND_KEYS = tuple(stage.name for stage in STAGES) + (
    "assignment-closed", "assignment-open", "assignment-job",
    "five-rerenew-preflight",
    "cpu-busy-start",
    "cpu-busy-resolve",
    "cpu-start",
    "cpu-verify",
)


class HarnessError(RuntimeError):
    pass


def require(condition: Any, message: str) -> None:
    if not condition:
        raise HarnessError(message)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def write_json(path: Path, value: Any, *, new: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x" if new else "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_commands(path: Path | None) -> dict[str, list[str]]:
    if path is None:
        return {}
    value = read_json(path)
    require(isinstance(value, dict), "commands file must be an object")
    commands = {}
    for key, argv in value.items():
        require(key in COMMAND_KEYS, f"unknown command key: {key}")
        require(isinstance(argv, list) and argv and all(isinstance(item, str) and item for item in argv),
                f"command {key} must be a nonempty argv array")
        commands[key] = argv
    return commands


def validate_commands(commands: dict[str, list[str]]) -> None:
    for key in COMMAND_KEYS:
        require(key in commands, f"UNIMPLEMENTED command: {key}")


def render_argv(template: list[str], values: dict[str, str]) -> list[str]:
    return [
        item.replace("{input}", values["input"]).replace("{output}", values["output"])
            .replace("{workspace}", values["workspace"]).replace("{python}", values["python"])
            .replace("{oldBinary}", values["oldBinary"]).replace("{nodeBinary}", values["nodeBinary"])
        for item in template
    ]


def path_identity(path: Path) -> dict[str, Any]:
    info = path.stat()
    return {"device": info.st_dev, "inode": info.st_ino, "path": str(path)}


def require_protected_tree(path: Path) -> None:
    import stat

    for item in (path, *path.parents):
        info = item.lstat()
        require(info.st_uid == 0 and not stat.S_ISLNK(info.st_mode) and not info.st_mode & 0o022,
                f"secure harness path must be root-owned and not group/other writable: {item}")


def validate_mount_policy(mounts: dict[str, dict[str, Any]]) -> None:
    require(set(mounts) == {"/config", "/state", "/var/run/docker.sock"},
            "container mount policy differs: exactly three approved mounts required")
    require(mounts["/config"]["RW"] is False and mounts["/state"]["RW"] is True
            and mounts["/var/run/docker.sock"]["RW"] is True, "container mount policy differs")


def validate_transition_link_archive(raw: bytes) -> None:
    import io
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = {member.name[2:] if member.name.startswith("./") else member.name: member
                   for member in archive.getmembers()}
    member = members.get("etc/saintvision/node-transition-approval")
    require(member is not None and member.issym() and member.linkname == "/config/transition-approval",
            "transition approval image link differs")


def validate_fully_expired_chain(raw: bytes) -> None:
    from cryptography import x509

    certificates = x509.load_pem_x509_certificates(raw)
    require(len(certificates) == 3, "old certificate chain must contain a leaf, issuer and root")
    constraints = [certificate.extensions.get_extension_for_class(x509.BasicConstraints).value for certificate in certificates]
    require([value.ca for value in constraints] == [False, True, True],
            "old certificate chain must contain a leaf, issuer and root")
    now = datetime.now(timezone.utc)
    require(all(certificate.not_valid_after_utc <= now for certificate in certificates),
            "old certificate chain is not fully expired")


def validate_cpu_events(events: list[dict[str, Any]], job_id: str, outcome: str) -> None:
    require(events, "CPU proof is empty")
    require(outcome in {"continued", "recovered"}, "CPU outcome must be continued or recovered")
    attempts = []
    started = completed = 0
    recovery = 0
    results = set()
    for event in events:
        require(isinstance(event, dict) and event.get("jobId") == job_id, "CPU proof job identity differs")
        require(type(event.get("attempt")) is int and event["attempt"] > 0, "CPU attempt must be positive")
        attempts.append(event["attempt"])
        kind = event.get("event")
        if kind == "started":
            started += 1
        elif kind in {"resumed", "recovered"}:
            recovery += 1
            require(kind == "resumed" if outcome == "continued" else kind == "recovered",
                    "CPU outcome and recovery event differ")
        elif kind == "completed":
            completed += 1
            require(isinstance(event.get("resultSha256"), str) and HEX.fullmatch(event["resultSha256"]),
                    "CPU completion requires a result digest")
            results.add(event["resultSha256"])
        else:
            raise HarnessError(f"unknown CPU proof event: {kind}")
    require(attempts == sorted(attempts), "CPU attempts are reordered")
    require(started == 1, "CPU job started more than once or disappeared")
    require(recovery >= 1, "CPU job did not continue or recover after restart")
    require(completed == 1 and len(results) == 1, "CPU result was lost or duplicated")


def validate_busy_events(events: list[dict[str, Any]], job_id: str) -> None:
    require(events, "busy CPU proof is empty")
    started = completed = 0
    results = set()
    for event in events:
        require(isinstance(event, dict) and event.get("jobId") == job_id, "busy CPU job identity differs")
        require(type(event.get("attempt")) is int and event["attempt"] > 0, "busy CPU attempt must be positive")
        if event.get("event") == "started":
            started += 1
        elif event.get("event") == "completed":
            completed += 1
            require(isinstance(event.get("resultSha256"), str) and HEX.fullmatch(event["resultSha256"]),
                    "busy CPU completion requires a result digest")
            results.add(event["resultSha256"])
        else:
            raise HarnessError("busy CPU job unexpectedly restarted or emitted an unknown event")
    require(started == 1 and completed == 1 and len(results) == 1,
            "busy CPU result was lost, duplicated or restarted")


def validate_stage_document(value: Any, stage: Stage) -> dict[str, dict[str, Any]]:
    require(isinstance(value, dict) and value.get("schemaVersion") == SCHEMA_OUTPUT,
            "stage output schema differs")
    require(value.get("stage") == stage.name and value.get("status") == "PASS",
            "stage did not complete in the required order")
    nodes = value.get("nodes")
    require(isinstance(nodes, dict) and set(nodes) == set(SLOTS), "stage output must declare all five nodes")
    active = {slot for slot in SLOTS if nodes[slot].get("active") is True}
    require(active == set(stage.active), f"active node set differs at {stage.name}")
    for slot, row in nodes.items():
        require(isinstance(row, dict) and set(row) == {"active", "certificateSha256", "generation", "channelVersion"},
                f"node output shape differs: {slot}")
        require(type(row["active"]) is bool, "active must be boolean")
        if row["active"]:
            require(isinstance(row["certificateSha256"], str) and HEX.fullmatch(row["certificateSha256"]),
                    f"certificate pin missing: {slot}")
            require(type(row["generation"]) is int and row["generation"] > 0, "invalid certificate generation")
            require(type(row["channelVersion"]) is int and row["channelVersion"] > 0, "invalid channel version")
        else:
            require(row["certificateSha256"] is None and row["generation"] is None and row["channelVersion"] is None,
                    f"inactive node carries credentials: {slot}")
    return nodes


def probe_retired(endpoint, server_pin, current, archived):
    import http.client
    import ssl
    from urllib.parse import urlsplit
    from inv.node_transport import NodeTLSClient

    # Credential-load errors, server validation errors and network failures
    # must propagate. Only a peer certificate alert is affirmative evidence.
    context = NodeTLSClient(ca_file=current / "ca.pem", certificate_file=archived / "cert.pem",
                            key_file=archived / "key.pem", timeout=5).context
    target = urlsplit(endpoint)
    conn = http.client.HTTPSConnection(target.hostname, target.port, context=context, timeout=5)
    try:
        conn.connect()
        require(digest(conn.sock.getpeercert(binary_form=True)) == server_pin, "negative probe server pin differs")
        conn.request("POST", "/v1/heartbeats", json.dumps({"nonce": uuid4().hex + uuid4().hex}),
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        # Node authenticates the client during TLS; an HTTP error alone is not a client certificate refusal.
        raise HarnessError(f"retired client completed TLS and received HTTP {response.status}")
    except ssl.SSLError as error:
        reasons = {"TLSV1_ALERT_UNKNOWN_CA": "untrusted-ca",
                   "SSLV3_ALERT_CERTIFICATE_EXPIRED": "expired", "TLSV1_ALERT_CERTIFICATE_EXPIRED": "expired",
                   "SSLV3_ALERT_CERTIFICATE_REVOKED": "revoked", "TLSV1_ALERT_CERTIFICATE_REVOKED": "revoked",
                   "SSLV3_ALERT_BAD_CERTIFICATE": "peer-bad-certificate",
                   "TLSV1_ALERT_BAD_CERTIFICATE": "peer-bad-certificate"}
        if isinstance(error, ssl.SSLCertVerificationError) or error.reason not in reasons:
            raise
        return reasons[error.reason]
    finally:
        conn.close()


class Harness:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.preserved_node = "nod_" + "Z" * 26
        self.post_open_jobs = []
        self.root = Path(args.root)
        self.work = Path(args.work).resolve()
        self.output = Path(args.output).resolve()
        self.old_binary_source = Path(args.old_node_binary).resolve()
        self.node_binary_source = Path(args.node_binary).resolve()
        self.commands = load_commands(args.commands)
        self.run_id = uuid4().hex[:12]
        self.prefix = "sv5h-" + self.run_id
        self.network = "bridge"
        self.old_image = self.prefix + "-old"
        self.current_image = self.prefix + "-current"
        self.cpu_image = self.prefix + "-cpu"
        self.cpu_image_id: str | None = None
        self.images = {"old": self.old_image, "current": self.current_image, "cpu": self.cpu_image}
        self.container_replacements: dict[str, str] = {}
        self.pg = self.prefix + "-pg"
        self.pg_volume = self.prefix + "-pgdata"
        self.tenant = str(uuid4())
        self.epoch = str(uuid4())
        self.node_ids = {slot: "nod_" + "23456"[index] * 26 for index, slot in enumerate(SLOTS)}
        self.node_addresses = {slot: f"127.0.0.{index + 2}" for index, slot in enumerate(SLOTS)}
        self.containers = {slot: self.prefix + "-" + slot for slot in SLOTS}
        self.node_ports: dict[str, int] = {}
        self.socket_gids = self.parse_socket_gids(args.socket_gids)
        self.identities: dict[str, Any] = {}
        self.previous_nodes: dict[str, dict[str, Any]] = {}
        self.refusals = []
        self.retired_controls: list[dict[str, Any]] = []
        self.completed: list[str] = []
        self.attempted = 0
        self.cpu_result: dict[str, Any] | None = None
        self.cpu_pending: dict[str, Any] | None = None
        self.busy_result: dict[str, Any] | None = None
        self.bootstrap_result: dict[str, Any] | None = None
        self.bootstrap_only = getattr(args, "bootstrap_only", False)
        self.dsn = ""
        self.current_command: str | None = None
        self.setup_done = False

    def parse_socket_gids(self, raw: str | None) -> dict[str, int]:
        if raw is None:
            return {}
        values = raw.split(",")
        require(len(values) == 5 and all(value.isdigit() and int(value) > 0 for value in values),
                "socket group list requires five positive integers")
        return dict(zip(SLOTS, map(int, values), strict=True))

    def docker(self, *args: str, check: bool = True) -> str:
        result = subprocess.run(["docker", *args], text=True, capture_output=True)
        if check and result.returncode:
            raise HarnessError(f"docker {args[0]} failed: {result.stderr.strip()[-300:]}")
        return (result.stdout if check else result.stdout + result.stderr).strip()

    def require_docker(self) -> None:
        require(shutil.which("docker") is not None, "Docker is required")
        require(os.name == "posix", "the disposable harness requires Linux")
        self.docker("version", "--format", "{{.Server.Version}}")

    def setup(self) -> None:
        require(not self.work.exists(), "work directory must be new")
        require(self.old_binary_source.is_file() and self.node_binary_source.is_file(), "node binaries are required")
        self.work.mkdir(parents=True, mode=0o755)
        self.work.chmod(0o755)
        require_protected_tree(self.work)
        for name in ("old", "current"):
            target = self.work / "bin" / name / "inv-node"
            target.parent.mkdir(parents=True)
            shutil.copyfile(self.old_binary_source if name == "old" else self.node_binary_source, target)
            target.chmod(0o755)
            if name == "current":
                recipe = self.root / "deploy/lan/Dockerfile.node"
                if os.environ.get("SV_CI_GOLANG"):
                    if __package__:
                        from .ci_images import render_recipe
                    else:
                        from ci_images import render_recipe
                    (target.parent / "Dockerfile").write_text(
                        render_recipe(recipe.read_text(encoding="utf-8"), os.environ), encoding="utf-8")
                else:
                    shutil.copyfile(recipe, target.parent / "Dockerfile")
            else:
                (target.parent / "Dockerfile").write_text(
                    "FROM alpine:3.21\nCOPY inv-node /inv-node\nRUN chmod 0755 /inv-node\n"
                    "COPY etc/saintvision/ /etc/saintvision/\nENTRYPOINT [\"/inv-node\"]\n",
                    encoding="utf-8",
                )
            self.install_transition_link(target.parent)
            self.docker("build", "-q", "-t", self.images[name], str(target.parent))
        require(shutil.which("go") is not None, "Go is required to build the synthetic CPU image")
        probe_build = self.work / "bin/cpu"
        probe_build.mkdir(parents=True)
        go_env = os.environ.copy() | {"GOOS": "linux", "GOARCH": "amd64", "CGO_ENABLED": "0"}
        for output, package in (("probe", "./tests/probe"), ("inv-supervisor", "./cmd/inv-supervisor")):
            result = subprocess.run(["go", "build", "-trimpath", "-o", str(probe_build / output), package],
                                    cwd=self.root / "services/node-agent", env=go_env,
                                    text=True, capture_output=True, timeout=180)
            require(result.returncode == 0, f"synthetic CPU Go build failed: {output}")
        shutil.copyfile(self.root / "deploy/lan/Dockerfile.probe", probe_build / "Dockerfile")
        self.docker("build", "--pull=false", "--network=none", "-q", "-t", self.cpu_image, str(probe_build))
        self.cpu_image_id = self.docker("image", "inspect", "-f", "{{.Id}}", self.cpu_image)
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", self.cpu_image_id), "synthetic CPU image ID is invalid")
        self.setup_pki()
        self.setup_postgres()
        self.setup_nodes()
        self.identities = self.capture_identities()
        write_json(self.work / "identities.json", self.identities, new=True)
        self.previous_nodes = self.initial_node_contract()
        self.setup_done = True

    def install_transition_link(self, context: Path) -> None:
        directory = context / "etc/saintvision"
        directory.mkdir(parents=True)
        (directory / "node-transition-approval").symlink_to("/config/transition-approval")

    def setup_pki(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.pki_now = now

        def name(common: str):
            return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

        def public(cert):
            return cert.public_bytes(serialization.Encoding.PEM)

        def private(key):
            return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption())

        def authority(label: str, not_before: datetime, root_after: datetime, issuer_after: datetime):
            root_key = Ed25519PrivateKey.generate()
            root = (x509.CertificateBuilder().subject_name(name(f"synthetic-five-fleet-{label}-root"))
                    .issuer_name(name(f"synthetic-five-fleet-{label}-root")).public_key(root_key.public_key())
                    .serial_number(x509.random_serial_number())
                    .not_valid_before(not_before).not_valid_after(root_after)
                    .add_extension(x509.BasicConstraints(ca=True, path_length=1), True)
                    .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), False)
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), False)
                    .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
                    .sign(root_key, None))
            issuer_key = Ed25519PrivateKey.generate()
            issuer = (x509.CertificateBuilder().subject_name(name(f"synthetic-five-fleet-{label}-issuer"))
                      .issuer_name(root.subject).public_key(issuer_key.public_key())
                      .serial_number(x509.random_serial_number())
                      .not_valid_before(not_before).not_valid_after(issuer_after)
                      .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
                      .add_extension(x509.SubjectKeyIdentifier.from_public_key(issuer_key.public_key()), False)
                      .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), False)
                      .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
                      .sign(root_key, None))
            return (issuer_key, issuer), public(issuer) + public(root)

        self.old_ca_value, self.old_ca_chain = authority(
            "old", now - timedelta(days=60), now - timedelta(days=1), now - timedelta(days=1)
        )
        self.ca_value, self.ca_chain = authority(
            "new", now - timedelta(minutes=1), now + timedelta(days=30), now + timedelta(days=20)
        )

        def leaf(key, uri: str, address: str | None, server: bool, ca_value, expired: bool = False):
            issuer_key, issuer = ca_value
            san = [x509.UniformResourceIdentifier(uri)]
            if address:
                san.append(x509.IPAddress(__import__("ipaddress").ip_address(address)))
            usage = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
            return (x509.CertificateBuilder().subject_name(name("synthetic-" + digest(uri.encode())[:12]))
                    .issuer_name(issuer.subject).public_key(key.public_key())
                    .serial_number(x509.random_serial_number())
                    .not_valid_before(now - timedelta(days=2) if expired else now - timedelta(minutes=1))
                    .not_valid_after(now - timedelta(days=1) if expired else now + timedelta(days=5))
                    .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                    .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False)
                    .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True)
                    .add_extension(x509.ExtendedKeyUsage([usage]), False)
                    .add_extension(x509.SubjectAlternativeName(san), False).sign(issuer_key, None))

        control_key = Ed25519PrivateKey.generate()
        control_uri = f"spiffe://saintvision.ai/tenant/{self.tenant}/control-plane/epoch/{self.epoch}"
        control = leaf(control_key, control_uri, None, False, self.old_ca_value, expired=True)
        control_dir = self.work / "control" / "current"
        control_dir.mkdir(parents=True)
        (control_dir / "ca.pem").write_bytes(self.old_ca_chain)
        (control_dir / "cert.pem").write_bytes(public(control) + self.old_ca_chain)
        (control_dir / "key.pem").write_bytes(private(control_key))
        (control_dir / "key.pem").chmod(0o600)
        signer = Ed25519PrivateKey.generate()
        signing = self.work / "policy-signing"
        signing.mkdir(parents=True, mode=0o755)
        signing.chmod(0o755)
        self.policy_signing_key = signing / "cpu-policy-key.pem"
        self.policy_signing_key.write_bytes(private(signer))
        self.policy_signing_key.chmod(0o640)
        if os.name == "posix" and os.geteuid() == 0:
            os.chown(self.policy_signing_key, 0, 1000)
        transition_operator = Ed25519PrivateKey.generate()
        self.transition_signing_key = signing / "transition-operator-key.pem"
        self.transition_signing_key.write_bytes(private(transition_operator))
        self.transition_signing_key.chmod(0o640)
        if os.name == "posix" and os.geteuid() == 0:
            os.chown(self.transition_signing_key, 0, 1000)
        operator = transition_operator.public_key()
        operator_pem = operator.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        operator_spki = operator.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        for slot in SLOTS:
            config = self.work / "nodes" / slot / "config"
            state = config / "state"
            if slot == "node5":
                # The harness retains its original public path for continuity checks.
                # Both paths refer to the same installed directory from before key generation.
                actual = Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/config")
                actual.mkdir(mode=0o755)
                config.mkdir(parents=True)
                subprocess.run(["mount","--bind",str(actual),str(config)],check=True)
                assert os.path.samefile(actual,config)
            (state / "journal").mkdir(parents=True)
            trust = config / "transition-approval"
            trust.mkdir(mode=0o755)
            trust.chmod(0o755)
            (trust / "operator.pub").write_bytes(operator_pem)
            (trust / "operator.spki-sha256").write_text(digest(operator_spki) + "\n", encoding="ascii")
            state.chmod(0o755)
            (state / "journal").chmod(0o700)
            if os.name == "posix" and os.geteuid() == 0:
                os.chown(state, 1000, 1000)
                os.chown(state / "journal", 1000, 1000)
            key = Ed25519PrivateKey.generate()
            node_id = self.node_ids[slot]
            uri = f"spiffe://saintvision.ai/tenant/{self.tenant}/node/{node_id}/epoch/{self.epoch}"
            expired = slot in INITIAL_ACTIVE
            ca_value, ca_chain = (self.old_ca_value, self.old_ca_chain) if expired else (self.ca_value, self.ca_chain)
            cert = leaf(key, uri, self.node_addresses[slot], True, ca_value, expired=expired)
            (config / "client-ca.pem").write_bytes(ca_chain)
            (config / "node-cert.pem").write_bytes(public(cert) + ca_chain)
            (config / "node-key.pem").write_bytes(private(key))
            (config / "node-key.pem").chmod(0o600)
            if os.name == "posix" and os.geteuid() == 0:
                os.chown(config / "node-key.pem", 1000, 1000)
            (config / "launch-signer.pub").write_bytes(signer.public_key().public_bytes_raw())
            expiry = now + timedelta(days=5)
            policy = {"tenantId": self.tenant, "nodeId": node_id, "recoveryEpoch": self.epoch,
                      "version": 1, "expiresAt": expiry.isoformat().replace("+00:00", "Z"),
                      "clientFingerprints": [digest(control.public_bytes(serialization.Encoding.DER))]}
            (state / "peer-policy.json").write_text(json.dumps(policy, sort_keys=True, separators=(",", ":")),
                                                    encoding="utf-8")
            (state / "initial-node.der").write_bytes(cert.public_bytes(serialization.Encoding.DER))
            # Bind source traversal and public inputs must also work under a private host umask.
            config.chmod(0o755)
            for public_file in (config / "client-ca.pem", config / "node-cert.pem", config / "launch-signer.pub",
                                trust / "operator.pub", trust / "operator.spki-sha256", state / "peer-policy.json"):
                public_file.chmod(0o644)


    def node_arguments(self, slot: str) -> list[str]:
        require(self.cpu_image_id is not None, "synthetic CPU image must be built before node startup")
        return [
            "--serve", "--tenant", self.tenant, "--node", self.node_ids[slot], "--epoch", self.epoch,
            "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json",
            "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem",
            "--client-ca", "/config/client-ca.pem", "--public-key", "/config/launch-signer.pub",
            "--profile", "lan-test-v1", "--image", self.cpu_image_id,
            "--executable", "/probe", "--socket", "/var/run/docker.sock",
            "--listen", "0.0.0.0:8443",
        ]

    def endpoint(self, slot: str) -> str:
        return f"https://{self.node_addresses[slot]}:{self.node_ports[slot]}"

    def setup_postgres(self) -> None:
        import psycopg

        password = uuid4().hex
        self.docker("run", "-d", "--name", self.pg, "--network", self.network,
                    "--mount", f"type=volume,src={self.pg_volume},dst=/var/lib/postgresql/data",
                    "-e", "POSTGRES_INITDB_ARGS=--auth-local=scram-sha-256 --auth-host=scram-sha-256",
                    "-e", "POSTGRES_PASSWORD=" + password, "-p", "127.0.0.1::5432", "postgres:16")
        port = self.host_port(self.pg, "5432/tcp")
        self.dsn = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
        deadline = time.monotonic() + 60
        while True:
            try:
                with psycopg.connect(self.dsn, connect_timeout=2) as conn:
                    conn.execute("SELECT 1")
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
        from alembic import command
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        config = Config(str(self.root / "alembic.ini"))
        config.set_main_option("script_location", str(self.root / "migrations"))
        revisions = ScriptDirectory.from_config(config)
        self.alembic_migration_count = len(tuple(revisions.walk_revisions()))
        migrations = sorted((self.root / "services/control-plane/src/inv/migrations").glob("*.sql"))
        expected = {
            "0001_core.sql": "708cf74734471961a49d527d1d2b0d6e4441e00ddf6739795492dfcd8f4063e9",
            "0002_approvals.sql": "394c6753fb5c3ea93c8c13db9c38c9d03f96b3f9786f2ec490e8e0591a9fb0de",
            "0003_tool_claims.sql": "84884ea924b5481547c345722db1bcfe0086425cd86d2824a57c4d089268c131",
            "0004_node_receipts.sql": "999f01ac897cfc772e419a30d4f1a32730864c3dc05e4ad0d8086a2b3efcd490",
            "0005_node_channels.sql": "00aa94cb17201b2611da0b3aa177c7b18774637304b91d0a569a8397d6312ad8",
            "0006_control_api.sql": "d9284d26f0e23ffe72fe591a132efc07b7384d459ac3ed988cb1326968df6609",
            "0007_delivery_queue.sql": "edce4a49c83c40478921f86bff0cb6760639e4e03f8b45b8bb1f2989bcf2e2dd",
            "0008_storage.sql": "9a7cfa35ba353fcdc7b03600724c75470220d165ada005648ed5ae30b6a306c4",
            "0009_node_snapshots.sql": "799e8f36beeba9f18fd9d5f36d45472c95f8ffb002aa707ccc0cc6adb271d26a",
            "0010_shards.sql": "88bd8f268a7c417b01e57dd25b686eed93de6012d7a2b9da55130b47f45b6623",
            "0011_results.sql": "b9e5e4b49ae88810554a2d7897e9b611601ea85413932446890950c4511c49c3",
            "0012_workspace_restore.sql": "d35d93a055246bdc307f94a9a1b00ad81e85bfc311c295a7a172b2e849df0066",
            "0013_placement_limits.sql": "7f1e7699e742d751c8547bfead0777a5fe26da4768b9a9a0219d7cd09e2df71d",
            "0014_reservation_aborts.sql": "4591b8b2e02754e7dc5dd9bb821fe7174ff3b021a775debbc064703b9f74470d",
            "0015_output_ingestions.sql": "9d2cbba6e05db2e78ec88f6cc8968ea8c015986a7b83629ac6f0fdb0600d583e",
            "0016_shard_parents.sql": "979fa577249fb86876405b775fd42948ca5f60af47c8b875b41776711144383d",
            "0017_workspace_checkouts.sql": "94022f64274b3f6f8da1e4cc3a461d65c6d3be8fa6b0b231c27202b072d9e465",
            "0018_workspace_resume.sql": "e7e42b113060001e052a96365c583c589499580e87d46861161ad7cf4e64c572",
            "0019_runtime_role.sql": "7eb1d0b9c6608a8eb2e3d69ee7838dd99daa5124eefd53f8fa0ff0a7490be662",
            "0020_shard_recovery.sql": "10fad974bb14b864950db9266b3634a9e314a52fc48d8214cbaabbabf07abc54",
            "0021_business_kernel.sql": "494f1e0dc9ead74b964e78b97fae23fa0635b00e7cac238e7a53a43370031fed",
            "0022_node_containment.sql": "eaee2ad2a2cac146acf2f4f823ad73e5fb34a0b831bdb6d647c5beafbfed6c22",
            "0023_containment_approvals.sql": "0e8deef463f1bd3b77f0d0492031a40c19035d08e9bed22a022d2d443c63e92f",
            "0024_workspace_bridge.sql": "553a87faa3a674790bc44551406df97f0d7e9446ce4b3f345a09dee71bf2517f",
            "0025_workspace_start.sql": "14e0cde39c2492790c77e01557c202fa17fa03488bdcf853aea7dd8a5ae60fec",
            "0026_object_store_locator.sql": "8f112732f95da989334b25bc2f23f09c6c93e97b7dd5510d3dfde1b9c6f9f080",
            "0027_model_version_measurements.sql": "f68677f0baa96e54c265b615ea87a097f56025f2e6505d9b7ec91e4fd7a693a2",
        }
        require({m.name:hashlib.sha256(m.read_bytes()).hexdigest() for m in migrations} == expected,
                "complete product database migration names and hashes are required")
        # Revision 0076 now embeds its own DDL. There is no detached 0028 SQL.
        fence = self.root / "migrations/versions/0076_node_renewal_fence.py"
        require(hashlib.sha256(fence.read_bytes()).hexdigest() == "e73360dc61495db2a8dade608db0246a29e995befd6e6457296babe148e0950e",
                "reviewed 0076 renewal fence migration required")
        self.migration_count = len(migrations)
        saved = {key: os.environ.get(key) for key in ("INV_MIGRATION_DSN", "INV_DATABASE_URL")}
        os.environ["INV_MIGRATION_DSN"] = self.dsn
        os.environ["INV_DATABASE_URL"] = self.dsn
        try:
            command.upgrade(config, "head")
        finally:
            for key, previous in saved.items():
                if previous is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = previous
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic-five-fleet')", (self.tenant,))
            conn.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s)", (self.epoch,))

    def host_port(self, container: str, target: str) -> int:
        value = self.docker("port", container, target)
        require(value, f"container has no published {target}: {container}")
        return int(value.splitlines()[0].rsplit(":", 1)[1])

    def expired_start(self, conn, slot):
        import ssl
        from cryptography import x509
        from cryptography.x509.oid import ExtendedKeyUsageOID

        config = self.work / "nodes" / slot / "config"
        validate_fully_expired_chain((config / "node-cert.pem").read_bytes())
        cert = x509.load_der_x509_certificate((config / "state/initial-node.der").read_bytes())
        require(cert == x509.load_pem_x509_certificate((config / "node-cert.pem").read_bytes()),
                "expired certificate binding differs")
        uris = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        expected = f"spiffe://saintvision.ai/tenant/{self.tenant}/node/{self.node_ids[slot]}/epoch/{self.epoch}"
        require(uris.get_values_for_type(x509.UniformResourceIdentifier) == [expected]
                and ExtendedKeyUsageOID.SERVER_AUTH in cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value,
                "expired fixture has the wrong server identity")
        control = self.work / "control/current"
        ctx = ssl.create_default_context(cafile=str(control / "ca.pem"))
        ctx.load_cert_chain(control / "cert.pem", control / "key.pem")
        node = self.node_ids[slot]
        def check_activity():
            # The bootstrap creates this Node's DB registration only after exit.
            activity = conn.execute(
                """SELECT EXISTS(SELECT FROM inv.nodes WHERE tenant_id=%s AND node_id=%s)
                       OR EXISTS(SELECT FROM inv.node_probes WHERE tenant_id=%s AND node_id=%s)
                       OR EXISTS(SELECT FROM inv.node_resource_snapshots WHERE tenant_id=%s AND node_id=%s)""",
                (self.tenant, node) * 3,
            ).fetchone()[0]
            require(not activity, "unexpected authenticated activity during expired startup")

        check_activity()
        container = self.containers[slot]
        self.docker("start", container)
        end = time.monotonic() + 12
        address = self.node_addresses[slot]
        while time.monotonic() < end:
            try:
                with socket.create_connection((address, self.node_ports[slot]), timeout=0.3) as tcp:
                    with ctx.wrap_socket(tcp, server_hostname=address):
                        raise HarnessError("expired Node established TLS")
            except (ConnectionError, TimeoutError, ssl.SSLEOFError, ssl.SSLZeroReturnError):
                pass
            # Certificate validation failure also fails the test: a TLS server answered.
            state = json.loads(self.docker("inspect", "-f", "{{json .State}}", container))
            if state["Status"] == "exited":
                require(state["ExitCode"] == 1 and not state["OOMKilled"] and not state["Error"],
                        "expired Node exited for an unexpected reason")
                logs = self.docker("logs", "--tail", "40", container, check=False)
                # The pinned binary returns this error before net.Listen. A bind
                # error, unreadable credential or invalid key has a different message.
                require("NODE-0042: Node server identity rejected" in logs, "expired identity refusal missing")
                check_activity()
                return logs
            require(state["Status"] == "running", "unexpected expired Node lifecycle state")
            time.sleep(0.05)
        raise HarnessError("expired Node failed to exit within 12 seconds")

    def setup_nodes(self) -> None:
        import psycopg
        from cryptography import x509

        host_socket_gid = Path("/var/run/docker.sock").stat().st_gid
        self.expired_logs = {}
        for slot in SLOTS:
            config = self.work / "nodes" / slot / "config"
            if slot == "node5":
                config = Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/config")
            state = config / "state"
            address = self.node_addresses[slot]
            with socket.socket() as reservation:
                reservation.bind((address, 0))
                self.node_ports[slot] = reservation.getsockname()[1]
            requested_group = self.socket_gids.get(slot, host_socket_gid)
            argv = ["create", "--name", self.containers[slot], "--hostname", "synthetic-" + slot,
                    "--network", "bridge", "--memory", "128m", "--cpus", "0.5", "--pids-limit", "64",
                    "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges", "--group-add", str(requested_group),
                    "--mount", f"type=bind,src={config},dst=/config,readonly",
                    "--mount", f"type=bind,src={state},dst=/state",
                    "--mount", "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock",
                    "-p", f"{address}:{self.node_ports[slot]}:8443", self.old_image,
                    *self.node_arguments(slot)]
            self.docker(*argv)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            require(self.preserved_node not in self.node_ids.values(), "fixture identity collision")
            conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,heartbeat_at) "
                         "VALUES(%s,%s,'offline',%s,now()-interval '30 days')",
                         (self.tenant,self.preserved_node,self.epoch))
            for slot in sorted(INITIAL_ACTIVE):
                self.expired_logs[slot] = self.expired_start(conn, slot)
                endpoint = self.endpoint(slot)
                node_id = self.node_ids[slot]
                cert_der = (self.work / "nodes" / slot / "config/state/initial-node.der").read_bytes()
                cert = x509.load_der_x509_certificate(cert_der)
                conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                             (self.tenant, node_id, self.epoch))
                conn.execute("INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,"
                             "certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,%s,%s,%s,true)",
                             (self.tenant, node_id, self.epoch, endpoint, digest(cert_der), cert.not_valid_after_utc))

    def initial_node_contract(self) -> dict[str, dict[str, Any]]:
        nodes = {}
        for slot in SLOTS:
            active = slot in INITIAL_ACTIVE
            nodes[slot] = {
                "active": active,
                "certificateSha256": digest((self.work / "nodes" / slot / "config/state/initial-node.der").read_bytes()) if active else None,
                "generation": 1 if active else None,
                "channelVersion": 1 if active else None,
            }
        return nodes

    def capture_identities(self) -> dict[str, Any]:
        import psycopg

        containers = {}
        for slot in SLOTS:
            containers[slot] = {
                "container": self.docker("inspect", "-f", "{{.Id}}", self.containers[slot]),
                "state": path_identity(self.work / "nodes" / slot / "config/state"),
            }
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()
            database = conn.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()
        return {
            "network": self.docker("network", "inspect", "-f", "{{.Id}}", self.network),
            "postgresContainer": self.docker("inspect", "-f", "{{.Id}}", self.pg),
            "postgresVolume": self.pg_volume,
            "postgresSystemIdentifier": str(row[0]),
            "databaseOid": int(database[0]),
            "nodes": containers,
        }

    def assert_identities(self, stage: Stage | None = None) -> None:
        current = self.capture_identities()
        for key in ("network", "postgresContainer", "postgresVolume", "postgresSystemIdentifier", "databaseOid"):
            require(current[key] == self.identities[key], f"persistent database or network identity changed: {key}")
        for slot in SLOTS:
            expected = self.identities["nodes"][slot]
            actual = current["nodes"][slot]
            require(actual["state"] == expected["state"], f"/state identity was replaced: {slot}")
            if actual["container"] == expected["container"]:
                continue
            allowed = stage is not None and (
                (stage.name == "three-transition" and slot in INITIAL_ACTIVE) or stage.addition == slot
            )
            require(allowed and slot not in self.container_replacements,
                    f"unapproved container replacement: {slot}")
            require(self.docker("inspect", "-f", "{{.Config.Image}}", self.containers[slot]) == self.current_image
                    and json.loads(self.docker("inspect", "-f", "{{json .Config.Entrypoint}}", self.containers[slot]))
                    == ["/inv-node"], f"replacement does not use approved /inv-node image: {slot}")
            require(self.docker("inspect", "-f", "{{.Image}}", self.containers[slot])
                    == self.docker("image", "inspect", "-f", "{{.Id}}", self.current_image),
                    f"replacement image digest differs: {slot}")
            self.container_replacements[slot] = stage.name
            self.identities["nodes"][slot]["container"] = actual["container"]

    def verify_bootstrap(self) -> None:
        import psycopg
        from cryptography import x509
        from inv.node_channels import ChannelProof

        self.assert_identities()
        new_chain = x509.load_pem_x509_certificates(self.ca_chain)
        require(len(new_chain) == 2 and all(
            certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            and certificate.not_valid_after_utc > datetime.now(timezone.utc) for certificate in new_chain
        ), "valid two-tier new CA chain required")
        validate_fully_expired_chain((self.work / "control/current/cert.pem").read_bytes())
        expired_nodes = []
        standby_nodes = []
        groups = {}
        with psycopg.connect(self.dsn) as conn:
            for slot in SLOTS:
                container = self.containers[slot]
                requested = self.socket_gids.get(slot, Path("/var/run/docker.sock").stat().st_gid)
                require(self.docker("inspect", "-f", "{{.Config.User}}", container) == "1000:1000",
                        f"container user differs: {slot}")
                require(self.docker("inspect", "-f", "{{.Config.Image}}", container) == self.old_image,
                        f"initial image differs: {slot}")
                configured_groups = {
                    int(value) for value in (json.loads(self.docker("inspect", "-f", "{{json .HostConfig.GroupAdd}}", container)) or [])
                }
                require(configured_groups == {requested}, f"unexpected supplementary groups: {slot}")
                mounts = {
                    row["Destination"]: row
                    for row in json.loads(self.docker("inspect", "-f", "{{json .Mounts}}", container))
                }
                validate_mount_policy(mounts)
                exported = subprocess.run(["docker", "export", container], capture_output=True, timeout=60)
                require(exported.returncode == 0, "docker export failed")
                validate_transition_link_archive(exported.stdout)
                trust = self.work / "nodes" / slot / "config/transition-approval"
                require_protected_tree(trust / "operator.pub")
                require_protected_tree(trust / "operator.spki-sha256")
                require(self.docker("inspect", "-f", "{{.State.Running}}", container) != "true",
                        f"initial container unexpectedly running: {slot}")
                groups[slot] = requested
                if slot not in INITIAL_ACTIVE:
                    standby_nodes.append(slot)
                    continue
                cert_der = (self.work / "nodes" / slot / "config/state/initial-node.der").read_bytes()
                cert = x509.load_der_x509_certificate(cert_der)
                validate_fully_expired_chain((self.work / "nodes" / slot / "config/node-cert.pem").read_bytes())
                require(cert.not_valid_after_utc <= datetime.now(timezone.utc), f"initial certificate is valid: {slot}")
                row = conn.execute("SELECT n.status,c.certificate_not_after FROM inv.nodes n "
                                   "JOIN inv.node_channels c ON c.tenant_id=n.tenant_id AND c.node_id=n.node_id "
                                   "WHERE n.tenant_id=%s AND n.node_id=%s",
                                   (self.tenant, self.node_ids[slot])).fetchone()
                require(row and row[0] == "offline" and row[1] <= datetime.now(timezone.utc),
                        f"expired node is not offline in DB: {slot}")
                proof = ChannelProof(self.tenant, self.node_ids[slot], self.epoch, 1,
                                     self.endpoint(slot), digest(cert_der))
                try:
                    self.client(self.work / "control/current").probe(
                        proof, {"nonce": uuid4().hex + uuid4().hex}
                    )
                except Exception:
                    pass
                else:
                    raise HarnessError(f"expired node accepted a heartbeat: {slot}")
                require("NODE-0042" in self.expired_logs[slot], f"expired refusal log missing: {slot}")
                expired_nodes.append(slot)
        require(len(expired_nodes) == 3 and len(standby_nodes) == 2, "initial expired-three-plus-two layout differs")
        require(len(set(self.node_addresses.values())) == len(SLOTS)
                and all(__import__("ipaddress").ip_address(value).is_loopback for value in self.node_addresses.values()),
                "node addresses must be unique synthetic loopback values")
        self.bootstrap_result = {
            "expiredCertificateNodes": expired_nodes,
            "oldChainFullyExpired": True,
            "oldControlChainExpired": True,
            "offlineNodes": expired_nodes,
            "oldImageNodes": expired_nodes,
            "standbyNodes": standby_nodes,
            "nodeAddresses": self.node_addresses,
            "execution": {"profileVersion": "lan-test-v1", "imageDigest": self.cpu_image_id, "executable": "/probe"},
            "heartbeatAccepted": False,
            "socketGroups": groups,
            "configReadOnly": True,
            "stateWritable": True,
            "mountCount": 3,
            "transitionApprovalLinkVerified": True,
            "identitiesStable": True,
            "twoTierCa": True,
            "productMigrationCount": self.migration_count,
            "alembicMigrationCount": self.alembic_migration_count,
        }

    def control_credentials(self) -> dict[str, Any]:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        path = self.work / "control/current"
        cert = x509.load_pem_x509_certificate((path / "cert.pem").read_bytes())
        return {"path": path, "fingerprint": digest(cert.public_bytes(serialization.Encoding.DER))}

    def snapshot_control(self, stage: str, credentials: dict[str, Any]) -> dict[str, Any]:
        """Capture the complete private fixture identity before the external stage can run."""
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        target = self.work / "control-history" / stage
        target.mkdir(parents=True, mode=0o700)
        checksums = {}
        for name in ("ca.pem", "cert.pem", "key.pem"):
            data = (credentials["path"] / name).read_bytes()
            with os.fdopen(os.open(target / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400), "wb") as stream:
                stream.write(data)
            checksums[name] = digest(data)
        cert = x509.load_pem_x509_certificate((target / "cert.pem").read_bytes())
        pin = digest(cert.public_bytes(serialization.Encoding.DER))
        require(pin == credentials["fingerprint"], "control changed while being archived")
        (target / "leaf.sha256").write_text(pin + "\n", encoding="ascii")
        if os.name == "posix":
            (target / "leaf.sha256").chmod(0o400)
            target.chmod(0o500)
        return dict(path=target, fingerprint=pin, files=checksums, retiredAtStage=stage)

    def checked_retired(self, archive, current):
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        folder = archive["path"]
        for name, expected in archive["files"].items():
            require(digest((folder / name).read_bytes()) == expected, "archived credential file changed")
        leaf = x509.load_pem_x509_certificate((folder / "cert.pem").read_bytes())
        pin = digest(leaf.public_bytes(serialization.Encoding.DER))
        require(pin == archive["fingerprint"] == (folder / "leaf.sha256").read_text("ascii").strip()
                and pin != current["fingerprint"], "old and current certificate identity differs from snapshot")
        return leaf

    def client(self, path: Path):
        from inv.node_transport import NodeTLSClient
        return NodeTLSClient(ca_file=path / "ca.pem", certificate_file=path / "cert.pem", key_file=path / "key.pem",
                             timeout=5)

    def heartbeat_diagnostic(self, path: Path, endpoint: str, nonce: str) -> str:
        import http.client
        from urllib.parse import urlsplit

        try:
            target = urlsplit(endpoint)
            connection = http.client.HTTPSConnection(
                target.hostname, target.port, context=self.client(path).context, timeout=5
            )
            connection.request("POST", "/v1/heartbeats", body=json.dumps({"nonce": nonce}),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            body = response.read(1024).decode("utf-8", "replace")
            result = f"status={response.status} contentType={response.getheader('Content-Type')} body={body}"
            connection.close()
            return result
        except Exception as error:
            return f"diagnostic={type(error).__name__}: {error}"

    def verify_nodes(self, nodes: dict[str, dict[str, Any]], expected_active: frozenset[str]) -> None:
        import psycopg
        from inv.node_channels import ChannelProof

        control = self.control_credentials()
        with psycopg.connect(self.dsn) as conn:
            registered = {row[0] for row in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s", (self.tenant,))}
            expected_ids = {self.node_ids[slot] for slot in expected_active}
            require(registered == expected_ids | {self.preserved_node}, "registered node set differs")
            kept = conn.execute("SELECT n.status,n.recovery_epoch::text,c.node_id FROM inv.nodes n "
                                "LEFT JOIN inv.node_channels c USING(tenant_id,node_id) "
                                "WHERE n.tenant_id=%s AND n.node_id=%s",(self.tenant,self.preserved_node)).fetchone()
            require(kept == ("offline",self.epoch,None), "preserved fixture identity changed")
            for slot in SLOTS:
                row = nodes[slot]
                if not row["active"]:
                    absent = conn.execute("SELECT count(*) FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                          (self.tenant, self.node_ids[slot])).fetchone()[0]
                    require(absent == 0, f"inactive node has a channel: {slot}")
                    continue
                actual = conn.execute("SELECT version,certificate_sha256,endpoint,enabled,recovery_epoch::text "
                                      "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                      (self.tenant, self.node_ids[slot])).fetchone()
                require(actual and actual[0] == row["channelVersion"] and actual[1] == row["certificateSha256"]
                        and actual[3] is True and actual[4] == self.epoch, f"channel evidence differs: {slot}")
                require(actual[2] == self.endpoint(slot), f"endpoint does not select the same container: {slot}")
                if self.docker("inspect", "-f", "{{.State.Running}}", self.containers[slot]) != "true":
                    state = self.docker("inspect", "-f", "{{json .State}}", self.containers[slot])
                    logs = self.docker("logs", "--tail", "40", self.containers[slot], check=False)
                    raise HarnessError(f"active node is stopped: {slot}: state={state} logs={logs[-1000:]}")
                proof = ChannelProof(self.tenant, self.node_ids[slot], self.epoch, row["channelVersion"], actual[2],
                                     row["certificateSha256"])
                nonce = uuid4().hex + uuid4().hex
                deadline = time.monotonic() + 30
                while True:
                    try:
                        reply = self.client(control["path"]).probe(proof, {"nonce": nonce})
                        break
                    except Exception as error:
                        if time.monotonic() >= deadline:
                            logs = self.docker("logs", "--tail", "40", self.containers[slot], check=False)
                            diagnostic = self.heartbeat_diagnostic(control["path"], actual[2], nonce)
                            raise HarnessError(
                                f"heartbeat failed for {slot}: client={type(error).__name__}: {error}; "
                                f"{diagnostic}; logs={logs[-1000:]}"
                            ) from error
                        time.sleep(0.25)
                require((reply.get("tenantId"), reply.get("nodeId"), reply.get("recoveryEpoch"), reply.get("nonce"))
                        == (self.tenant, self.node_ids[slot], self.epoch, nonce), f"authenticated heartbeat differs: {slot}")

    def reject_client(self, credentials, nodes, stage):
        import psycopg
        from inv.node_channels import ChannelProof

        current = self.control_credentials()
        with psycopg.connect(self.dsn) as conn:
            for slot in SLOTS:
                row = nodes[slot]
                if not row["active"]:
                    continue
                endpoint = conn.execute("SELECT endpoint FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                        (self.tenant, self.node_ids[slot])).fetchone()[0]
                require(endpoint == self.endpoint(slot), "retirement endpoint differs")
                proof = ChannelProof(self.tenant, self.node_ids[slot], self.epoch, row["channelVersion"], endpoint,
                                     row["certificateSha256"])
                nonce = uuid4().hex + uuid4().hex
                reply = self.client(current["path"]).probe(proof, {"nonce": nonce})
                require((reply.get("tenantId"), reply.get("nodeId"), reply.get("recoveryEpoch"), reply.get("nonce"))
                        == (self.tenant, self.node_ids[slot], self.epoch, nonce), "current credential probe failed")
                leaf = self.checked_retired(credentials, current)
                now = datetime.now(timezone.utc)
                valid = leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc
                if stage == credentials["retiredAtStage"] and stage != "three-transition":
                    require(valid, "ordinary renewal requires an unexpired predecessor")
                policy = read_json(self.work / "nodes" / slot / "config/state/peer-policy.json")
                pins = policy["clientFingerprints"]
                require(isinstance(pins, list) and current["fingerprint"] in pins, "current policy pin missing")
                excluded = credentials["fingerprint"] not in pins
                require(excluded, "current policy still permits the prior credential")
                require(now >= leaf.not_valid_before_utc, "prior credential not yet valid")
                reason = probe_retired(endpoint, proof.certificate_sha256, current["path"], credentials["path"])
                require(reason != "expired" or not valid, "peer expiry contradicts certificate validity")
                self.refusals.append(dict(stage=stage, archivedAt=credentials["retiredAtStage"], slot=slot,
                                          validAtProbe=valid, priorPinExcluded=excluded, refusal=reason))

    def run_external(
        self,
        key: str,
        extra: dict[str, Any] | None = None,
        *,
        expected_returncode: int = 0,
        require_output: bool = True,
        timeout: int = 900,
    ) -> dict[str, Any]:
        require(key in self.commands, f"UNIMPLEMENTED command: {key}")
        directory = self.work / "commands" / key / f"{time.time_ns()}-{uuid4().hex[:8]}"
        directory.mkdir(parents=True)
        input_path = directory / "input.json"
        output_path = directory / "output.json"
        value = {
            "schemaVersion": SCHEMA_INPUT,
            "scenario": getattr(self.args, "scenario", "rollout"),
            "preservedNode": self.preserved_node,
            "command": key,
            "stageIndex": next((index + 1 for index, stage in enumerate(STAGES) if stage.name == key), None),
            "runId": self.run_id,
            "workspace": str(self.work),
            "repository": str(self.root),
            "tenant": self.tenant,
            "epoch": self.epoch,
            "database": {"dsn": self.dsn},
            "binaries": {"old": str(self.work / "bin/old/inv-node"), "current": str(self.work / "bin/current/inv-node")},
            "images": self.images,
            "execution": {"profileVersion": "lan-test-v1", "imageDigest": self.cpu_image_id, "executable": "/probe"},
            "transitionApproval": {
                "containerPath": "/etc/saintvision/node-transition-approval",
                "linkTarget": "/config/transition-approval",
                "signingKeyPath": str(self.transition_signing_key),
            },
            "network": self.network,
            "commandForms": {
                "transition": "tools/node_transition.py ACTION --state DIR --bundle DIR --approval FILE --signature FILE",
                "closure": "tools/node_transition_closure.py challenge|close --state DIR --approval FILE --signature FILE [--observations DIR]",
                "firstRenewal": "lan_pilot.py --state DIR prepare-authorized-batch --bridge-kind closure --authorization FILE --authorization-signature FILE",
                "renewal": "lan_pilot.py --state DIR prepare-leaf-rotation-batch",
                "handover": "tools/node_fleet_handover.py --state DIR --adapter FILE --membership FILE --membership-signature FILE --approval FILE --signature FILE --bundle DIR --slot node1|node5 --csr FILE --leaf FILE --delivery FILE [--resume] --until enrolled|handed-over",
            },
            "securePathRequirements": "root-owned through every parent; no group/other write permission",
            "nodes": {
                slot: {
                    "nodeId": self.node_ids[slot], "container": self.containers[slot],
                    "address": self.node_addresses[slot],
                    "config": str(self.work / "nodes" / slot / "config"),
                    "transitionApproval": str(self.work / "nodes" / slot / "config/transition-approval"),
                    "state": str(self.work / "nodes" / slot / "config/state"),
                    "hostPort": self.node_ports[slot],
                    "endpoint": self.endpoint(slot),
                    "socketGroup": self.socket_gids.get(slot, Path("/var/run/docker.sock").stat().st_gid),
                    "active": self.previous_nodes[slot]["active"],
                } for slot in SLOTS
            },
            "previousNodes": self.previous_nodes,
            "extra": extra or {},
        }
        write_json(input_path, value, new=True)
        values = {"input": str(input_path), "output": str(output_path), "workspace": str(self.work),
                  "python": sys.executable, "oldBinary": str(self.work / "bin/old/inv-node"),
                  "nodeBinary": str(self.work / "bin/current/inv-node")}
        argv = render_argv(self.commands[key], values)
        if len(argv) >= 2 and argv[0] == sys.executable and argv[1].startswith("tests/five_fleet_"):
            # The fixed renewal command redacts exceptions; retain source coordinates
            # without changing its return code, evidence or input.
            argv = [sys.executable, str(Path(__file__).with_name("node_five_fleet_diagnostics.py").resolve()),
                    "--fixture", *argv[1:]]
        env = os.environ.copy() | {"NODE_FIVE_FLEET_INPUT": str(input_path), "NODE_FIVE_FLEET_OUTPUT": str(output_path)}
        result = subprocess.run(argv, cwd=self.root, env=env, text=True, capture_output=True, timeout=timeout)
        self.current_command = key
        (directory / "stdout.txt").write_text(result.stdout, encoding="utf-8")
        (directory / "stderr.txt").write_text(result.stderr, encoding="utf-8")
        require(result.returncode == expected_returncode,
                f"external command returned {result.returncode}, expected {expected_returncode}: {key}")
        if result.returncode != 0:
            return {"returncode": result.returncode}
        require(not require_output or output_path.is_file(), f"external command wrote no output: {key}")
        return read_json(output_path) if require_output else {"returncode": 0}

    def run_stage(self, stage: Stage) -> None:
        self.attempted += 1
        before_control = self.snapshot_control(stage.name, self.control_credentials())
        continuity = getattr(self.args, "scenario", "rollout") in ("cpu-short-restart", "cpu-continuity") and stage.name == "five-rerenew"
        extra = {"preflightCompleted": True, "cpuStart": self.cpu_start_contract()} if continuity else None
        output = self.run_external(stage.name, extra)
        nodes = validate_stage_document(output, stage)
        self.assert_identities(stage)
        if continuity:
            self.cpu_started_after_stage()
        for slot in SLOTS:
            old = self.previous_nodes[slot]
            new = nodes[slot]
            if stage.addition == slot:
                require(not old["active"] and new["generation"] == 1 and new["channelVersion"] == 1,
                        f"addition did not start at generation/channel 1: {slot}")
            elif stage.renew and new["active"]:
                require(old["active"] and new["generation"] == old["generation"] + 1
                        and new["certificateSha256"] != old["certificateSha256"]
                        and new["channelVersion"] > old["channelVersion"], f"renewal did not advance: {slot}")
            elif old["active"]:
                require((new["generation"], new["certificateSha256"], new["channelVersion"])
                        == (old["generation"], old["certificateSha256"], old["channelVersion"]),
                        f"unchanged stage mutated a device: {slot}")
        self.verify_nodes(nodes, stage.active)
        after_control = self.control_credentials()
        control_changed = before_control["fingerprint"] != after_control["fingerprint"]
        if stage.renew:
            require(control_changed, "renewal did not replace the prior control credential")
        if control_changed:
            self.retired_controls.append(before_control)
        if self.retired_controls:
            self.reject_client(self.retired_controls[-1], nodes, stage.name)
        if stage.name == "reject-old-certificates":
            require(self.retired_controls, "no retired control certificates were recorded")
            for retired in self.retired_controls:
                self.reject_client(retired, nodes, stage.name)
        self.previous_nodes = nodes
        self.completed.append(stage.name)

    def cpu_busy_refusal(self) -> None:
        proof = self.work / "cpu/busy-proof.jsonl"
        proof.parent.mkdir(parents=True, exist_ok=True)
        started = self.run_external("cpu-busy-start", {"nodeSlot": "node2", "proofPath": str(proof)})
        require(started.get("schemaVersion") == SCHEMA_CPU and started.get("status") == "STARTED",
                "busy CPU start receipt is invalid")
        job_id = started.get("jobId")
        require(isinstance(job_id, str) and job_id and started.get("proofPath") == str(proof),
                "busy CPU start does not bind its proof")
        identity = path_identity(proof)
        prefix = proof.read_bytes()
        refused = self.run_external(
            "five-rerenew",
            {"negativeCpuBusy": True, "cpuBusyJobId": job_id, "proofPath": str(proof)},
            expected_returncode=1,
            require_output=False,
        )
        require(refused["returncode"] == 1, "busy renewal was not refused before execution")
        self.assert_identities()
        self.verify_nodes(self.previous_nodes, ALL_ACTIVE)
        resolved = self.run_external("cpu-busy-resolve", {"nodeSlot": "node2", "jobId": job_id,
                                                          "proofPath": str(proof)})
        require(resolved.get("schemaVersion") == SCHEMA_CPU and resolved.get("status") == "PASS"
                and resolved.get("jobId") == job_id, "busy CPU completion receipt is invalid")
        require(path_identity(proof) == identity and proof.read_bytes().startswith(prefix),
                "busy CPU proof was replaced or truncated")
        events = [json.loads(line) for line in proof.read_text(encoding="utf-8").splitlines()]
        validate_busy_events(events, job_id)
        self.busy_result = {"jobId": job_id, "renewalRefusalExit": 1, "completedResults": 1}

    def cpu_preflight(self) -> None:
        preflight = self.run_external("five-rerenew-preflight", {"nodeSlot": "node2"})
        require(preflight.get("schemaVersion") == SCHEMA_CPU and preflight.get("status") == "PREFLIGHT_OK",
                "renewal preflight did not complete before CPU assignment")
        self.assert_identities()
        self.verify_nodes(self.previous_nodes, ALL_ACTIVE)

    def cpu_start_contract(self) -> dict[str, Any]:
        directory = self.work / "cpu"
        directory.mkdir(parents=True, exist_ok=True)
        proof = directory / "restart-proof.jsonl"
        input_path = directory / "start-input.json"
        output_path = directory / "start-output.json"
        write_json(input_path, {
            "schemaVersion": SCHEMA_CPU_INPUT,
            "command": "cpu-start",
            "runId": self.run_id,
            "nodeSlot": "node2",
            "nodeId": self.node_ids["node2"],
            "container": self.containers["node2"],
            "profileVersion": "lan-test-v1",
            "imageDigest": self.cpu_image_id,
            "executable": "/probe",
            "proofPath": str(proof),
            "policySigningKeyPath": str(self.policy_signing_key),
            "preflightCompleted": True,
            "renewalStage": "five-rerenew",
        }, new=True)
        return {
            "command": "cpu-start",
            "argv": self.commands["cpu-start"],
            "inputPath": str(input_path),
            "outputPath": str(output_path),
            "callAfter": "five-rerenew-preflight",
            "callBefore": "any node restart",
        }

    def cpu_started_after_stage(self) -> None:
        directory = self.work / "cpu"
        proof = directory / "restart-proof.jsonl"
        started = read_json(directory / "start-output.json")
        require(started.get("schemaVersion") == SCHEMA_CPU and started.get("status") == "STARTED",
                "CPU start receipt is invalid")
        job_id = started.get("jobId")
        require(isinstance(job_id, str) and job_id and started.get("proofPath") == str(proof) and proof.is_file(),
                "CPU start receipt does not bind the durable proof")
        self.cpu_pending = {
            "jobId": job_id,
            "proofPath": str(proof),
            "identity": path_identity(proof),
            "prefix": proof.read_bytes(),
            "container": self.containers["node2"],
        }
        self.cpu_result = {"jobId": job_id, "preflightCompleted": True,
                           "assignedInsideRenewalBeforeRestart": True}

    def cpu_verify_after_stage(self) -> None:
        require(self.cpu_pending is not None, "CPU assignment is missing before renewal")
        pending = self.cpu_pending
        self.assert_identities()
        self.verify_nodes(self.previous_nodes, ALL_ACTIVE)
        job_id = pending["jobId"]
        proof = Path(pending["proofPath"])
        finished = self.run_external("cpu-verify", {"nodeSlot": "node2", "jobId": job_id, "proofPath": str(proof),
                                                    "restartContainer": pending["container"],
                                                    "preflightCompleted": True, "renewalCompleted": True})
        require(finished.get("schemaVersion") == SCHEMA_CPU and finished.get("status") == "PASS"
                and finished.get("jobId") == job_id, "CPU completion receipt is invalid")
        outcome = finished.get("outcome")
        require(path_identity(proof) == pending["identity"], "CPU proof file was replaced")
        raw = proof.read_bytes()
        require(raw.startswith(pending["prefix"]), "CPU proof history was removed")
        events = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        if self.args.scenario == "cpu-short-restart":
            require(outcome == "interrupted" and len(events) == 2
                    and events[0] == {"jobId":job_id,"attempt":1,"event":"started"}
                    and events[1] == {"jobId":job_id,"attempt":1,"event":"interrupted",
                                      "reason":"cancelled","exitCode":events[1].get("exitCode")}
                    and events[1]["exitCode"] in (137,143), "expected one interrupted attempt")
            self.cpu_result = {"jobId":job_id,"outcome":outcome,"failedRuns":1,"successfulRuns":0,
                               "exitCode":events[1]["exitCode"],"reason":"cancelled","verifiedAfterRenewal":True}
            self.cpu_pending = None
            return
        validate_cpu_events(events, job_id, outcome)
        self.cpu_result = {"jobId": job_id, "outcome": outcome, "completedResults": 1,
                           "restartedNode": "node2", "preflightCompleted": True,
                           "assignedInsideRenewalBeforeRestart": True, "verifiedAfterRenewal": True}
        self.cpu_pending = None

    def cleanup(self) -> None:
        if not self.work.exists():
            return
        for name in [*self.containers.values(), self.pg]:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "volume", "rm", self.pg_volume], capture_output=True)
        for image in self.images.values():
            subprocess.run(["docker", "image", "rm", "-f", image], capture_output=True)

    def run(self) -> dict[str, Any]:
        self.require_docker()
        if not self.bootstrap_only:
            validate_commands(self.commands)
        try:
            self.setup()
            self.verify_bootstrap()
            if self.bootstrap_only:
                return self.result("BOOTSTRAP_VERIFIED")
            continuity = self.args.scenario != "rollout"
            idle = self.args.scenario == "cpu-idle-restart"
            for stage in STAGES:
                if not continuity and self.completed and stage.name != "reject-old-certificates":
                    receipt = self.run_external("assignment-closed", {"nextStage":stage.name})
                    require(receipt.get("status") == "CLOSED", "assignment closure unverified")
                if continuity and stage.name == "five-rerenew":
                    self.verify_assignment_open("short-cohort")
                    self.cpu_busy_refusal()
                    self.cpu_preflight()
                    if idle:
                        container = self.containers["node2"]
                        before_restart = self.docker("inspect", "--format", "{{.Id}} {{.State.StartedAt}}", container).split()
                if continuity and not idle and stage.name == "five-rerenew":
                    from fleet_cpu_events import capture
                    with capture(self.docker, self.work / "cpu"):
                        self.run_stage(stage)
                else:
                    self.run_stage(stage)
                if continuity and stage.name == "five-rerenew":
                    if idle:
                        after = self.docker("inspect", "--format", "{{.Id}} {{.State.StartedAt}}", container).split()
                        require(len(after) == len(before_restart) == 2 and after[0] == before_restart[0]
                                and after[1] != before_restart[1], "same idle node must have restarted")
                        new = self.run_external("assignment-job", {"nodeSlot":"node2"})
                        require(new.get("status") == "PASS" and new.get("nodeSlot") == "node2"
                                and new.get("jobId") and new["jobId"] != self.busy_result["jobId"],
                                "separately approved post-restart job required")
                        self.cpu_result = {"outcome":"idle-restart","completedResults":2,"restartedNode":"node2"}
                    else:
                        self.cpu_verify_after_stage()
            require(self.completed == [stage.name for stage in STAGES], "not all stages executed")
            if not continuity:
                self.verify_assignment_open("six-day-cohort")
                jobs = set()
                for slot in SLOTS:
                    receipt = self.run_external("assignment-job", {"nodeSlot": slot})
                    require(receipt.get("status") == "PASS" and receipt.get("nodeSlot") == slot
                            and isinstance(receipt.get("jobId"), str) and receipt["jobId"]
                            and receipt["jobId"] not in jobs, "distinct post-closure work receipt required")
                    jobs.add(receipt["jobId"])
                    self.post_open_jobs.append(slot)
            return self.result("PASS")
        except Exception as error:
            return self.result("FAIL", error)
        finally:
            self.cleanup()

    def verify_assignment_open(self, cohort):
        receipt = self.run_external("assignment-open", {"cohort":cohort})
        require(receipt.get("status") == "OPEN" and receipt.get("cohort") == cohort,
                "assignment opening unverified")

    def result(self, status: str, error: Exception | None = None) -> dict[str, Any]:
        failure = None
        if error is not None:
            text = str(error)
            known = (
                ("UNIMPLEMENTED", "UNIMPLEMENTED_COMMAND"),
                ("Docker is required", "DOCKER_UNAVAILABLE"),
                ("docker build failed", "NODE_IMAGE_BUILD_FAILED"),
                ("docker create failed", "NODE_CONTAINER_CREATE_FAILED"),
                ("docker start failed", "NODE_CONTAINER_START_FAILED"),
                ("expired initial node unexpectedly serves", "EXPIRED_NODE_RUNNING"),
                ("expired node did not refuse its identity", "EXPIRED_NODE_REFUSAL_MISSING"),
                ("initial image differs", "INITIAL_IMAGE_DIFFERS"),
                ("container mount policy differs", "CONTAINER_MOUNT_POLICY_DIFFERS"),
                ("unexpected supplementary groups", "CONTAINER_GROUPS_DIFFER"),
                ("initial container unexpectedly running", "INITIAL_CONTAINER_RUNNING"),
                ("initial certificate is valid", "INITIAL_CERTIFICATE_VALID"),
                ("expired node is not offline in DB", "EXPIRED_NODE_NOT_OFFLINE"),
                ("expired node accepted a heartbeat", "EXPIRED_HEARTBEAT_ACCEPTED"),
                ("two-tier CA chain required", "TWO_TIER_CA_REQUIRED"),
                ("persistent database or network identity changed", "PERSISTENT_IDENTITY_CHANGED"),
                ("/state identity was replaced", "STATE_IDENTITY_CHANGED"),
            )
            code = next((value for marker, value in known if marker in text), "HARNESS_VERIFICATION_FAILED")
            failure = {"name": type(error).__name__, "code": code,
                       "stageIndex": None if self.bootstrap_only else min(len(self.completed) + 1, len(STAGES)),
                       "command": self.current_command}
        value = {"schemaVersion": "node-five-fleet-result:1", "status": status,
                 "mode": "bootstrap-only" if self.bootstrap_only else getattr(self.args, "scenario", "rollout"),
                 "executedStages": len(self.completed), "attemptedStages": self.attempted,
                 "completedStages": self.completed, "bootstrap": self.bootstrap_result,
                 "cpuBusyRefusal": self.busy_result, "cpuRestart": self.cpu_result,
                 "postOpenJobs": self.post_open_jobs,
                 "failure": failure, "retiredCredentialChecks": self.refusals}
        write_json(self.output, value)
        public = self.work / "public-results"
        write_json(public / "stage-summary.json", {
            "schemaVersion": "node-five-fleet-public-stages:1", "status": status, "mode": value["mode"],
            "executedStages": len(self.completed), "attemptedStages": self.attempted,
            "completedStages": self.completed, "containerReplacements": self.container_replacements,
            "failure": failure,
        })
        write_json(public / "cpu-result.json", {
            "schemaVersion": "node-five-fleet-public-cpu:1",
            "busyRefusal": self.busy_result,
            "restart": self.cpu_result if self.cpu_result and self.cpu_result.get("completedResults") == 1 else None,
        })
        return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("rollout","cpu-idle-restart","cpu-short-restart","cpu-continuity"), default="rollout")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--old-node-binary", required=True)
    parser.add_argument("--node-binary", required=True)
    parser.add_argument("--commands", type=Path)
    parser.add_argument("--socket-gids", help="five comma-separated per-device supplementary socket groups")
    parser.add_argument("--bootstrap-only", action="store_true",
                        help="verify only PostgreSQL, three old Nodes, two standby Nodes and persistent identities")
    args = parser.parse_args(argv)
    try:
        result = Harness(args).run()
    except Exception as error:
        result = {"schemaVersion": "node-five-fleet-result:1", "status": "FAIL",
                  "mode": "bootstrap-only" if args.bootstrap_only else "fleet-stages", "executedStages": 0,
                  "attemptedStages": 0, "completedStages": [], "bootstrap": None,
                  "cpuBusyRefusal": None, "cpuRestart": None,
                  "failure": {"name": type(error).__name__,
                              "code": "UNIMPLEMENTED_COMMAND" if "UNIMPLEMENTED" in str(error) else "HARNESS_VERIFICATION_FAILED",
                              "stageIndex": None if args.bootstrap_only else 1, "command": None}}
        write_json(Path(args.output).resolve(), result)
    print(json.dumps(result, sort_keys=True))
    bootstrap_ok = result["status"] == "BOOTSTRAP_VERIFIED" and result["executedStages"] == 0
    fleet_ok = result["status"] == "PASS" and result["executedStages"] == len(STAGES)
    return 0 if bootstrap_ok or fleet_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
