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


class Harness:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.root = Path(args.root)
        self.work = Path(args.work).resolve()
        self.output = Path(args.output).resolve()
        self.old_binary_source = Path(args.old_node_binary).resolve()
        self.node_binary_source = Path(args.node_binary).resolve()
        self.commands = load_commands(args.commands)
        self.run_id = uuid4().hex[:12]
        self.prefix = "sv5h-" + self.run_id
        self.network = self.prefix + "-net"
        self.pg = self.prefix + "-pg"
        self.pg_volume = self.prefix + "-pgdata"
        self.tenant = str(uuid4())
        self.epoch = str(uuid4())
        self.node_ids = {slot: "nod_" + "23456"[index] * 26 for index, slot in enumerate(SLOTS)}
        self.containers = {slot: self.prefix + "-" + slot for slot in SLOTS}
        self.node_ports: dict[str, int] = {}
        self.socket_gids = self.parse_socket_gids(args.socket_gids)
        self.identities: dict[str, Any] = {}
        self.previous_nodes: dict[str, dict[str, Any]] = {}
        self.retired_controls: list[dict[str, Any]] = []
        self.completed: list[str] = []
        self.attempted = 0
        self.cpu_result: dict[str, Any] | None = None
        self.busy_result: dict[str, Any] | None = None
        self.bootstrap_result: dict[str, Any] | None = None
        self.bootstrap_only = getattr(args, "bootstrap_only", False)
        self.dsn = ""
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
        self.docker("network", "create", self.network)
        self.setup_pki()
        self.setup_postgres()
        self.setup_nodes()
        self.identities = self.capture_identities()
        write_json(self.work / "identities.json", self.identities, new=True)
        self.previous_nodes = self.initial_node_contract()
        self.verify_nodes(self.previous_nodes, INITIAL_ACTIVE)
        self.setup_done = True

    def setup_pki(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.pki_now = now

        def name(common: str):
            return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

        def ca(common: str):
            key = Ed25519PrivateKey.generate()
            cert = (x509.CertificateBuilder().subject_name(name(common)).issuer_name(name(common))
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=30))
                    .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
                    .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
                    .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
                    .sign(key, None))
            return key, cert

        def leaf(ca_value, key, uri: str, address: str | None, server: bool):
            ca_key, ca_cert = ca_value
            san = [x509.UniformResourceIdentifier(uri)]
            if address:
                san.append(x509.IPAddress(__import__("ipaddress").ip_address(address)))
            usage = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
            cert = (x509.CertificateBuilder().subject_name(name("synthetic-" + digest(uri.encode())[:12])).issuer_name(ca_cert.subject)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=5))
                    .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                    .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False)
                    .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True)
                    .add_extension(x509.ExtendedKeyUsage([usage]), False)
                    .add_extension(x509.SubjectAlternativeName(san), False).sign(ca_key, None))
            return cert

        def private(key):
            return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption())

        def public(cert):
            return cert.public_bytes(serialization.Encoding.PEM)

        self.ca_value = ca("synthetic-five-fleet-old-ca")
        control_key = Ed25519PrivateKey.generate()
        control_uri = f"spiffe://saintvision.ai/tenant/{self.tenant}/control-plane/epoch/{self.epoch}"
        control = leaf(self.ca_value, control_key, control_uri, None, False)
        control_dir = self.work / "control" / "current"
        control_dir.mkdir(parents=True)
        (control_dir / "ca.pem").write_bytes(public(self.ca_value[1]))
        (control_dir / "cert.pem").write_bytes(public(control) + public(self.ca_value[1]))
        (control_dir / "key.pem").write_bytes(private(control_key))
        (control_dir / "key.pem").chmod(0o600)
        signer = Ed25519PrivateKey.generate()
        for slot in SLOTS:
            config = self.work / "nodes" / slot / "config"
            state = self.work / "nodes" / slot / "state"
            config.mkdir(parents=True)
            (state / "journal").mkdir(parents=True)
            state.chmod(0o755)
            (state / "journal").chmod(0o700)
            if os.name == "posix" and os.geteuid() == 0:
                os.chown(state, 1000, 1000)
                os.chown(state / "journal", 1000, 1000)
            key = Ed25519PrivateKey.generate()
            node_id = self.node_ids[slot]
            uri = f"spiffe://saintvision.ai/tenant/{self.tenant}/node/{node_id}/epoch/{self.epoch}"
            cert = leaf(self.ca_value, key, uri, "127.0.0.1", True)
            (config / "ca.pem").write_bytes(public(self.ca_value[1]))
            (config / "node-cert.pem").write_bytes(public(cert) + public(self.ca_value[1]))
            (config / "node-key.pem").write_bytes(private(key))
            (config / "node-key.pem").chmod(0o600)
            if os.name == "posix" and os.geteuid() == 0:
                os.chown(config / "node-key.pem", 1000, 1000)
            (config / "signer.pub").write_bytes(signer.public_key().public_bytes_raw())
            expiry = min(cert.not_valid_after_utc, control.not_valid_after_utc)
            policy = {"tenantId": self.tenant, "nodeId": node_id, "recoveryEpoch": self.epoch,
                      "version": 1, "expiresAt": expiry.isoformat().replace("+00:00", "Z"),
                      "clientFingerprints": [digest(control.public_bytes(serialization.Encoding.DER))]}
            (state / "peer-policy.json").write_text(json.dumps(policy, sort_keys=True, separators=(",", ":")),
                                                    encoding="utf-8")
            launch = state / "launch.sh"
            launch.write_text(self.launch_script(slot, "old"), encoding="utf-8")
            (state / "initial-node.der").write_bytes(cert.public_bytes(serialization.Encoding.DER))

    def launch_script(self, slot: str, generation: str) -> str:
        arguments = (
            f"/opt/{generation}/inv-node", "--serve", "--tenant", self.tenant,
            "--node", self.node_ids[slot], "--epoch", self.epoch,
            "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json",
            "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem",
            "--client-ca", "/config/ca.pem", "--public-key", "/config/signer.pub",
            "--profile", "lan-observe-v1", "--image", "sha256:" + "a" * 64,
            "--executable", "/fixture", "--socket", "/var/run/docker.sock",
            "--listen", "0.0.0.0:8443",
        )
        return "#!/bin/sh\nexec " + " ".join(arguments) + "\n"

    def setup_postgres(self) -> None:
        import psycopg

        password = uuid4().hex
        self.docker("run", "-d", "--name", self.pg, "--network", self.network,
                    "--mount", f"type=volume,src={self.pg_volume},dst=/var/lib/postgresql/data",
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
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            migrations = sorted((self.root / "services/control-plane/src/inv/migrations").glob("*.sql"))[:5]
            require(len(migrations) == 5, "five initial database migrations are required")
            for migration in migrations:
                conn.execute(migration.read_text(encoding="utf-8-sig"))
            conn.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic-five-fleet')", (self.tenant,))
            conn.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s)", (self.epoch,))

    def host_port(self, container: str, target: str) -> int:
        value = self.docker("port", container, target)
        require(value, f"container has no published {target}: {container}")
        return int(value.splitlines()[0].rsplit(":", 1)[1])

    def setup_nodes(self) -> None:
        import psycopg
        from cryptography import x509

        host_socket_gid = Path("/var/run/docker.sock").stat().st_gid
        for slot in SLOTS:
            config = self.work / "nodes" / slot / "config"
            state = self.work / "nodes" / slot / "state"
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                self.node_ports[slot] = reservation.getsockname()[1]
            groups = sorted({host_socket_gid, self.socket_gids.get(slot, host_socket_gid)})
            argv = ["create", "--name", self.containers[slot], "--hostname", "synthetic-" + slot,
                    "--network", self.network, "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,nosuid,size=32m"]
            for group in groups:
                argv += ["--group-add", str(group)]
            argv += [
                "--mount", f"type=bind,src={config},dst=/config,readonly",
                "--mount", f"type=bind,src={state},dst=/state",
                "--mount", f"type=bind,src={self.work / 'bin/old'},dst=/opt/old,readonly",
                "--mount", f"type=bind,src={self.work / 'bin/current'},dst=/opt/current,readonly",
                "--mount", "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock",
                "-p", f"127.0.0.1:{self.node_ports[slot]}:8443", "alpine:3.21", "/bin/sh", "/state/launch.sh",
            ]
            self.docker(*argv)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            for slot in sorted(INITIAL_ACTIVE):
                self.docker("start", self.containers[slot])
                if self.docker("inspect", "-f", "{{.State.Running}}", self.containers[slot]) != "true":
                    state = self.docker("inspect", "-f", "{{json .State}}", self.containers[slot])
                    logs = self.docker("logs", "--tail", "40", self.containers[slot], check=False)
                    raise HarnessError(f"initial node exited: {slot}: state={state} logs={logs[-1000:]}")
                endpoint = f"https://127.0.0.1:{self.node_ports[slot]}"
                node_id = self.node_ids[slot]
                cert_der = (self.work / "nodes" / slot / "state/initial-node.der").read_bytes()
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
                "certificateSha256": digest((self.work / "nodes" / slot / "state/initial-node.der").read_bytes()) if active else None,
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
                "state": path_identity(self.work / "nodes" / slot / "state"),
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

    def assert_identities(self) -> None:
        import psycopg

        current = self.capture_identities()
        require(current == self.identities, "database, container, network or /state identity was replaced")

    def verify_bootstrap(self) -> None:
        self.assert_identities()
        self.verify_nodes(self.previous_nodes, INITIAL_ACTIVE)
        old_nodes = []
        standby_nodes = []
        groups = {}
        for slot in SLOTS:
            container = self.containers[slot]
            requested = self.socket_gids.get(slot, Path("/var/run/docker.sock").stat().st_gid)
            require(self.docker("inspect", "-f", "{{.Config.User}}", container) == "1000:1000",
                    f"container user differs: {slot}")
            configured_groups = {
                int(value) for value in (json.loads(self.docker("inspect", "-f", "{{json .HostConfig.GroupAdd}}", container)) or [])
            }
            require(requested in configured_groups, f"requested Docker socket group missing: {slot}")
            mounts = {
                row["Destination"]: row
                for row in json.loads(self.docker("inspect", "-f", "{{json .Mounts}}", container))
            }
            require(mounts["/config"]["RW"] is False and mounts["/state"]["RW"] is True
                    and mounts["/var/run/docker.sock"]["RW"] is True, f"container mount policy differs: {slot}")
            running = self.docker("inspect", "-f", "{{.State.Running}}", container) == "true"
            if not running:
                require(slot not in INITIAL_ACTIVE, f"initial active node is stopped: {slot}")
                standby_nodes.append(slot)
                groups[slot] = requested
                continue
            require(self.docker("exec", container, "id", "-u") == "1000", f"container UID differs: {slot}")
            require(self.docker("exec", container, "id", "-g") == "1000", f"container GID differs: {slot}")
            actual_groups = {int(value) for value in self.docker("exec", container, "id", "-G").split()}
            require(requested in actual_groups, f"effective Docker socket group missing: {slot}")
            self.docker("exec", container, "test", "-S", "/var/run/docker.sock")
            denied = subprocess.run(
                ["docker", "exec", container, "/bin/sh", "-c", "touch /config/.sv5h-write"],
                capture_output=True,
            )
            require(denied.returncode != 0, f"/config is writable: {slot}")
            require(not (self.work / "nodes" / slot / "config/.sv5h-write").exists(),
                    "read-only config probe reached the host")
            self.docker("exec", container, "/bin/sh", "-c",
                        "touch /state/.sv5h-write && rm /state/.sv5h-write")
            require(slot in INITIAL_ACTIVE, f"standby node unexpectedly started: {slot}")
            require("/opt/old/inv-node" in self.docker("top", container), f"old binary is not serving: {slot}")
            old_nodes.append(slot)
            groups[slot] = requested
        require(len(old_nodes) == 3 and len(standby_nodes) == 2, "initial three-plus-two layout differs")
        self.bootstrap_result = {
            "heartbeatNodes": old_nodes,
            "oldBinaryNodes": old_nodes,
            "standbyNodes": standby_nodes,
            "socketGroups": groups,
            "configReadOnly": True,
            "stateWritable": True,
            "identitiesStable": True,
        }

    def control_credentials(self) -> dict[str, Any]:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        path = self.work / "control/current"
        cert = x509.load_pem_x509_certificate((path / "cert.pem").read_bytes())
        return {"path": path, "fingerprint": digest(cert.public_bytes(serialization.Encoding.DER))}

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
            require(registered == expected_ids, "registered node set differs")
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
                port = self.node_ports[slot]
                require(actual[2] == f"https://127.0.0.1:{port}", f"endpoint does not select the same container: {slot}")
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

    def reject_client(self, credentials: dict[str, Any], nodes: dict[str, dict[str, Any]]) -> None:
        import psycopg
        from inv.node_channels import ChannelProof

        with psycopg.connect(self.dsn) as conn:
            for slot in SLOTS:
                row = nodes[slot]
                if not row["active"]:
                    continue
                endpoint = conn.execute("SELECT endpoint FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                        (self.tenant, self.node_ids[slot])).fetchone()[0]
                proof = ChannelProof(self.tenant, self.node_ids[slot], self.epoch, row["channelVersion"], endpoint,
                                     row["certificateSha256"])
                try:
                    self.client(credentials["path"]).probe(proof, {"nonce": uuid4().hex + uuid4().hex})
                except Exception:
                    continue
                raise HarnessError(f"retired control certificate was accepted by {slot}")

    def run_external(
        self,
        key: str,
        extra: dict[str, Any] | None = None,
        *,
        expected_returncode: int = 0,
        require_output: bool = True,
    ) -> dict[str, Any]:
        require(key in self.commands, f"UNIMPLEMENTED command: {key}")
        directory = self.work / "commands" / key / f"{time.time_ns()}-{uuid4().hex[:8]}"
        directory.mkdir(parents=True)
        input_path = directory / "input.json"
        output_path = directory / "output.json"
        value = {
            "schemaVersion": SCHEMA_INPUT,
            "command": key,
            "stageIndex": next((index + 1 for index, stage in enumerate(STAGES) if stage.name == key), None),
            "runId": self.run_id,
            "workspace": str(self.work),
            "repository": str(self.root),
            "tenant": self.tenant,
            "epoch": self.epoch,
            "database": {"dsn": self.dsn},
            "binaries": {"old": str(self.work / "bin/old/inv-node"), "current": str(self.work / "bin/current/inv-node")},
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
                    "config": str(self.work / "nodes" / slot / "config"),
                    "state": str(self.work / "nodes" / slot / "state"),
                    "hostPort": self.node_ports[slot],
                    "endpoint": f"https://127.0.0.1:{self.node_ports[slot]}",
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
        env = os.environ.copy() | {"NODE_FIVE_FLEET_INPUT": str(input_path), "NODE_FIVE_FLEET_OUTPUT": str(output_path)}
        result = subprocess.run(argv, cwd=self.root, env=env, text=True, capture_output=True, timeout=900)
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
        before_control = self.control_credentials()
        extra = {"preflightCompleted": True, "cpuRestart": self.cpu_result} if stage.name == "five-rerenew" else None
        output = self.run_external(stage.name, extra)
        nodes = validate_stage_document(output, stage)
        self.assert_identities()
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
        if stage.name == "three-transition":
            require(control_changed, "initial transition must retire the old control certificate")
        if control_changed:
            self.retired_controls.append(before_control)
        if self.retired_controls:
            self.reject_client(self.retired_controls[-1], nodes)
        if stage.name == "reject-old-certificates":
            require(self.retired_controls, "no retired control certificates were recorded")
            for retired in self.retired_controls:
                self.reject_client(retired, nodes)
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

    def cpu_check(self) -> None:
        preflight = self.run_external("five-rerenew-preflight", {"nodeSlot": "node2"})
        require(preflight.get("schemaVersion") == SCHEMA_CPU and preflight.get("status") == "PREFLIGHT_OK",
                "renewal preflight did not complete before CPU assignment")
        self.assert_identities()
        self.verify_nodes(self.previous_nodes, ALL_ACTIVE)
        proof = self.work / "cpu/restart-proof.jsonl"
        started = self.run_external("cpu-start", {"nodeSlot": "node2", "proofPath": str(proof),
                                                 "preflightCompleted": True})
        require(started.get("schemaVersion") == SCHEMA_CPU and started.get("status") == "STARTED",
                "CPU start receipt is invalid")
        job_id = started.get("jobId")
        require(isinstance(job_id, str) and job_id and started.get("proofPath") == str(proof),
                "CPU start receipt does not bind the durable proof")
        require(proof.is_file(), "CPU start wrote no durable proof")
        identity = path_identity(proof)
        prefix = proof.read_bytes()
        container = self.containers["node2"]
        self.docker("restart", container)
        self.assert_identities()
        self.verify_nodes(self.previous_nodes, ALL_ACTIVE)
        finished = self.run_external("cpu-verify", {"nodeSlot": "node2", "jobId": job_id, "proofPath": str(proof),
                                                    "restartContainer": container, "preflightCompleted": True})
        require(finished.get("schemaVersion") == SCHEMA_CPU and finished.get("status") == "PASS"
                and finished.get("jobId") == job_id, "CPU completion receipt is invalid")
        outcome = finished.get("outcome")
        require(path_identity(proof) == identity, "CPU proof file was replaced")
        raw = proof.read_bytes()
        require(raw.startswith(prefix), "CPU proof history was removed")
        events = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        validate_cpu_events(events, job_id, outcome)
        self.cpu_result = {"jobId": job_id, "outcome": outcome, "completedResults": 1,
                           "restartedNode": "node2", "preflightCompleted": True}

    def cleanup(self) -> None:
        if not self.work.exists():
            return
        for name in [*self.containers.values(), self.pg]:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "network", "rm", self.network], capture_output=True)
        subprocess.run(["docker", "volume", "rm", self.pg_volume], capture_output=True)

    def run(self) -> dict[str, Any]:
        self.require_docker()
        if not self.bootstrap_only:
            validate_commands(self.commands)
        try:
            self.setup()
            self.verify_bootstrap()
            if self.bootstrap_only:
                return self.result("BOOTSTRAP_VERIFIED")
            for stage in STAGES:
                if stage.name == "five-rerenew":
                    self.cpu_busy_refusal()
                    self.cpu_check()
                self.run_stage(stage)
            require(self.completed == [stage.name for stage in STAGES], "not all stages executed")
            return self.result("PASS")
        except Exception as error:
            return self.result("FAIL", error)
        finally:
            self.cleanup()

    def result(self, status: str, error: Exception | None = None) -> dict[str, Any]:
        value = {"schemaVersion": "node-five-fleet-result:1", "status": status,
                 "mode": "bootstrap-only" if self.bootstrap_only else "fleet-stages",
                 "executedStages": len(self.completed), "attemptedStages": self.attempted,
                 "completedStages": self.completed, "bootstrap": self.bootstrap_result,
                 "cpuBusyRefusal": self.busy_result, "cpuRestart": self.cpu_result}
        if error is not None:
            value["error"] = f"{type(error).__name__}: {error}"
        write_json(self.output, value)
        return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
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
                  "error": f"{type(error).__name__}: {error}"}
        write_json(Path(args.output).resolve(), result)
    print(json.dumps(result, sort_keys=True))
    bootstrap_ok = result["status"] == "BOOTSTRAP_VERIFIED" and result["executedStages"] == 0
    fleet_ok = result["status"] == "PASS" and result["executedStages"] == len(STAGES)
    return 0 if bootstrap_ok or fleet_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
