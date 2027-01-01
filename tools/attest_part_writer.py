"""Independent root-side MinIO audit. Never pass admin credentials to the application."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import traceback
from urllib.parse import quote, urlsplit

IMAGE = "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
# The audit client has its own lock, independent of the server version.
if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("MINIO_IMAGE") == IMAGE.replace("docker.io/", "mirror.gcr.io/"):
    IMAGE = IMAGE.replace("docker.io/", "mirror.gcr.io/")
POLICIES = Path(__file__).resolve().parents[1] / "deploy/intranet/storage"


def require(condition):
    if not condition:
        raise ValueError("storage authority not established")


def mc(*args):
    endpoint = urlsplit(os.environ["INV_OBJECT_STORE_ENDPOINT"])
    require(endpoint.scheme == "https" or (endpoint.scheme == "http" and endpoint.hostname == "127.0.0.1"))
    require(not (endpoint.username or endpoint.password or endpoint.path or endpoint.query or endpoint.fragment))
    user = quote(os.environ["MINIO_ROOT_USER"], safe="")
    password = quote(os.environ["MINIO_ROOT_PASSWORD"], safe="")
    alias = f"{endpoint.scheme}://{user}:{password}@{endpoint.netloc}"
    trust = []
    if endpoint.hostname == "storage.sv.internal":
        require(endpoint.netloc == "storage.sv.internal:9444" and endpoint.scheme == "https")
        ca = Path(os.environ["INV_UPLOAD_CA"])
        require(ca.is_absolute() and ca.is_file() and not ca.is_symlink() and "," not in str(ca))
        require(ca.stat().st_uid == 0 and not ca.stat().st_mode & 0o022)
        trust = ["--add-host", "storage.sv.internal:127.0.0.1",
                 "--mount", f"type=bind,src={ca},dst=/root/.mc/certs/CAs/storage.crt,readonly",
                 "--env", "SSL_CERT_FILE=/root/.mc/certs/CAs/storage.crt"]
    p = subprocess.run(
        ["docker", "run", "--pull=never", "--rm", "-i", "--network", "host", *trust, "--entrypoint", "/bin/sh",
         IMAGE, "-ec", 'read -r MC_HOST_local; export MC_HOST_local; exec mc --json "$@"',
         "sh", *args], input=alias + "\n", capture_output=True, text=True, timeout=10, check=True)
    rows = [json.loads(line) for line in p.stdout.splitlines()]
    require(rows and all(r["status"] == "success" for r in rows))
    return rows


def normalize(policy):
    if isinstance(policy, str):
        policy = json.loads(policy)
    for statement in policy["Statement"]:
        for field in ("Action", "Resource"):
            value = statement[field]
            statement[field] = sorted(value) if isinstance(value, list) else [value]
    return policy


def audit():
    issued = int(time.time())
    bucket = os.environ["INV_OBJECT_STORE_BUCKET"]
    prefix = os.environ["INV_OBJECT_STORE_PREFIX"]
    writer = os.environ["INV_OBJECT_STORE_ACCESS_KEY_ID"]
    require(bucket == "saintvision-objects" and prefix in {"saintvision/product", "saintvision-u6"})
    root = os.environ["MINIO_ROOT_USER"]
    require(root and writer and writer != root)
    users = mc("admin", "user", "list", "local")
    actual = {u["accessKey"]: u["policyName"] for u in users}
    require(len(actual) == len(users) and all(u["userStatus"] == "enabled" for u in users))
    require(actual.get(writer) == "saintvision-product")
    require(sorted(actual.values()) in (["saintvision-product"], ["saintvision-pitr", "saintvision-product"]))
    require(mc("admin", "group", "list", "local") == [{"status": "success"}])
    identities = mc("admin", "accesskey", "ls", "local", "--all")
    require({i["user"] for i in identities} == set(actual) | {root})
    require(all(not i["stsKeys"] and not i["svcaccs"] for i in identities))
    result, = mc("admin", "policy", "entities", "local")
    mappings = result["result"]["policyMappings"]
    require(len(mappings) == len(users))
    require(all(not m["groups"] and len(m["users"]) == 1
                and actual[m["users"][0]] == m["policy"] for m in mappings))
    for policy in actual.values():
        record, = mc("admin", "policy", "info", "local", policy)
        expected = POLICIES / (policy.removeprefix("saintvision-") + "-policy.json")
        require(normalize(record["policyInfo"]["Policy"]) == normalize(json.loads(expected.read_bytes())))
    for name, address in (("identity_openid", "config_url"), ("identity_ldap", "server_addr")):
        config, = mc("admin", "config", "get", "local", name)
        settings, = config["config"]
        # Default claim names and LDAP search filters are nonempty even on a
        # fresh server. Require the actual connection setting to be present and blank.
        values = {item["key"]: item["value"] for item in settings["kv"]}
        require(settings["subSystem"] == name and len(values) == len(settings["kv"]))
        require(values[address] == "" and values.get("enable", "") in ("", "off"))
    public, = mc("anonymous", "get-json", "local/" + bucket)
    require(public["permission"] == "private")
    version, = mc("version", "info", "local/" + bucket)
    require(version["versioning"] == {"status": "", "MFADelete": ""})
    require(0 <= time.time() - issued < 60)
    return {"checkedAt": issued, "exclusive": True, "versioning": "never",
            "scope": {"endpoint": os.environ["INV_OBJECT_STORE_ENDPOINT"], "bucket": bucket,
                      "prefix": prefix, "writer": hashlib.sha256(writer.encode()).hexdigest()}}


def main():
    path = Path(os.environ["INV_PART_WRITER_PROOF"])
    require(os.geteuid() == 0 and path.is_absolute())
    require(path.parent.stat().st_uid == 0 and not path.parent.stat().st_mode & 0o022)
    refresh(path)


def refresh(path):
    temporary = None
    try:
        proof = audit()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temporary = Path(f.name)
            f.write(json.dumps(proof).encode())
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o644)
        os.replace(temporary, path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        lines = [str(frame.lineno) for frame in traceback.extract_tb(exc.__traceback__)
                 if frame.filename == __file__]
        raise SystemExit("No cleanup proof issued. Audit lines " + ",".join(lines)) from None
