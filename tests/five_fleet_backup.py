"""Verify the synthetic pre-transition recovery set without publishing its contents."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile

from cryptography.hazmat.primitives import serialization
from five_fleet_bootstrap import private_write
from node_fixed_backup import CONFIRM, PURPOSE, check_cutover
from node_finalization_release import age_authenticator


def recovery_set(request, *, create=False, inspection=None):
    root = Path(request["workspace"])
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
        raise ValueError("isolated hosted recovery set required")
    initial = root/"operator/approvals/initial/approval.json"
    grant = json.loads(initial.read_bytes())
    folder = root/"operator/recovery"
    directory = folder/"backups"
    nodes = sorted(dev["nodeId"] for dev in request["nodes"].values())
    identity = folder/'age-identity'
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        with os.fdopen(os.open(identity,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as private:
            subprocess.run(["/usr/bin/age-keygen"],stdout=private,stderr=subprocess.DEVNULL,check=True)
        recipient=subprocess.check_output(["/usr/bin/age-keygen","-y",str(identity)],stderr=subprocess.DEVNULL).decode().strip()
        artifacts = {}
        def store(name, write):
            fd = os.open(directory/name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            with os.fdopen(fd, "w+b") as stream:
                with subprocess.Popen(["/usr/bin/age","-r",recipient],stdin=subprocess.PIPE,stdout=stream,
                                      stderr=subprocess.DEVNULL) as encrypt:
                    try:
                        write(encrypt.stdin)
                    finally:
                        encrypt.stdin.close()
                    if encrypt.wait(timeout=1800):
                        raise ValueError("synthetic backup encryption failed")
                stream.flush()
                os.fsync(stream.fileno())
                stream.seek(0)
                artifacts[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        def database(stream):
            from psycopg.conninfo import conninfo_to_dict
            name = os.getenv("TRANSITION_FIXTURE_POSTGRES_CONTAINER") or ("sv5h-" + request["runId"] + "-pg")
            dbname = conninfo_to_dict(request["database"]["dsn"])["dbname"]
            if inspection is None:
                raise ValueError("database backup requires the fenced inspection login")
            login, reader, password = inspection
            subprocess.run(["docker", "exec", "-e", "PGPASSWORD", name, "pg_dump", "-h", "127.0.0.1",
                            "-U", login, "--role", reader, "--no-password", "-Fc", dbname],
                           env=dict(os.environ, PGPASSWORD=password), check=True, stdout=stream,
                           stderr=subprocess.DEVNULL)
        store("control-db.dump", database)
        for slot, dev in request["nodes"].items():
            base = root/"nodes"/slot/"config"
            if Path(dev["config"]) != base or Path(dev["state"]) != base/"state":
                raise ValueError("unexpected fixture backup source")
            for role, source in (("config", base), ("state", base/"state")):
                def archive(stream):
                    with tarfile.open(mode="w|", fileobj=stream) as tar:
                        for entry in sorted(source.iterdir()):
                            if role != "config" or entry.name != "state":
                                tar.add(entry, arcname=entry.name)
                store(dev["nodeId"] + "-" + role + ".tar", archive)
        payload = dict(purpose=PURPOSE, operation=grant["operation"], tenant=request["tenant"],
                       epoch=request["epoch"], nodes=nodes, previousBatch=grant["batch"],
                       expires=grant["expires"], beforeTransition=True, backups=artifacts)
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        signer = serialization.load_pem_private_key((root/"policy-signing/transition-operator-key.pem").read_bytes(), None)
        private_write(folder/"backup.json", raw)
        from node_transition_approval import TRUST
        private_write(TRUST/"first-release-inventories"/(grant["operation"]+".sha256"),hashlib.sha256(raw).hexdigest().encode())
        private_write(folder/"backup.sig", signer.sign(PURPOSE.encode() + b"\0" + raw))
    return check_cutover(confirmation=CONFIRM, raw=(folder/"backup.json").read_bytes(),
                         signature=(folder/"backup.sig").read_bytes(), directory=directory,
                         operation=grant["operation"], tenant=request["tenant"], epoch=request["epoch"],
                         nodes=nodes, previous_batch=grant["batch"],authenticate=age_authenticator(identity))
