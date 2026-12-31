"""Isolated CI only. Exercise real Docker volume copies and Compose mounts."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from inv.ids import new_id
from jwt_support import jwt_fixture
from tools import prepare_server_config as config


def rehearsal(tmp):
    image = config.docker("image", "inspect", "--format", "{{.Id}}", "rehearsal:config")
    identity = jwt_fixture(tmp, str(uuid4()))
    url = "/run/saintvision/"
    data = "/var/lib/saintvision/"
    node = new_id("nod")
    api = dict(business=True, identity=dict(
        tenant_id=identity.tenant, issuer=identity.issuer, audience=identity.audience,
        client_ids=["synthetic-web"], jwks_file=url+"jwks.json"),
        workspace=dict(nodeId=node, workingRoot=data+"working", snapshotObjectRoot=data+"objects",
                       restoreRoot=data+"restore", signingKeyFile=url+"sign.key",
                       tls=dict(ca_file=url+"ca.pem", certificate_file=url+"client.pem",
                                key_file=url+"client.key")))
    (tmp / "api.json").write_text(json.dumps(api))
    verifier = tmp / "roots.json"
    verifier.write_text(json.dumps(dict(maxReadBytes=128, roots=[dict(
        nodeId=node, contributionId=new_id("stc"), contributionVersion=1,
        path=config.MODEL_ROOT+"/linear")])))
    for name in ("sign.key", "client.key", "ca.pem", "client.pem"):
        (tmp / name).write_text("fixture")
    for volume in ("old", "candidate", "rotated"):
        if volume == "rotated":
            (tmp / "client.pem").write_text("rotated")
        config.prepare(tmp, "model-config-"+volume, image, storage_sample=volume != "old",
                       model_verifier_file=None if volume == "old" else verifier)
    compose = tmp / "compose.yml"
    for volume in ("old", "candidate", "rotated", "old"):
        selected = "model-config-"+volume
        compose.write_text(json.dumps({"services": {"control-plane": {
            "image": "rehearsal:config", "command": ["sleep", "300"],
            "network_mode": "none", "volumes": ["api:/run/saintvision:ro"]}},
            "volumes": {"api": {"external": True, "name": selected}}}))
        base = ["docker", "compose", "-p", "model-volume-rehearsal", "-f", str(compose)]
        if volume != "old":
            base.extend(["-f", "deploy/release/local-models.compose.yml"])
        def run(*args):
            return subprocess.check_output([*base, *args], text=True).strip()

        run("up", "-d", "--no-build", "--pull", "never", "--force-recreate")
        for phase in ("created", "restarted"):
            if phase == "restarted":
                run("restart", "control-plane")
            container = run("ps", "-q", "control-plane")
            mounts = json.loads(config.docker("inspect", "--format", "{{json .Mounts}}", container))
            assert all(not m["RW"] for m in mounts)
            assert next(m for m in mounts if m["Destination"] == url.rstrip("/"))["Name"] == selected
            assert any(m["Destination"] == config.MODEL_ROOT for m in mounts) == (volume != "old")
            raw = run("exec", "-T", "control-plane", "cat", url+"api.json")
            loaded = json.loads(raw)
            assert ("modelVerifier" in loaded) == ("storageSample" in loaded) == (volume != "old")
            assert run("exec", "-T", "control-plane", "cat", url+"client.pem") == (
                "rotated" if volume == "rotated" else "fixture")
            if volume != "old":
                assert run("exec", "-T", "control-plane", "cat", config.MODEL_ROOT+"/linear/data.bin") == "[2,1]"
            print(volume, phase, "verified")
    run("down")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        rehearsal(Path(folder))
