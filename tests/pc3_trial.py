"""Run the operator Compose forms, on real throw-away services only."""
import json
import os
from pathlib import Path
import subprocess as sp
import time
from urllib.request import urlopen

SOURCE = "2402cb031e076f8f1cdc21ba8532cfa478646402"
APPS = ("control-plane", "worker", "observer")
DATA = ("postgres", "minio")


def exercise(site, version):
    assert site.rev == SOURCE and os.environ['RUNNER_ENVIRONMENT'] == 'github-hosted'
    env = site.args["ENV_FILE"]
    def invoke(*args, expect=True):
        script = 'set -eu; set -a; . "$1"; set +a; shift; export INV_RELEASE_SOURCE_SHA=' + SOURCE + '; exec "$@"'
        process = sp.run(["bash", "-c", script, "trial", env, *args], stdin=sp.DEVNULL, capture_output=True,
                         timeout=155)
        assert (process.returncode == 0) is expect, (args[:2], process.returncode)
        return process.stdout

    def compose(*args):
        return invoke("docker","compose","--project-name","second","-f","docker-compose.prod.yml",*args)

    def info(role):
        return json.loads(invoke("docker","inspect","saintvision-"+role))[0]

    def row(role):
        spec = info(role)
        return spec["Id"],spec["State"]["StartedAt"],spec["Image"]

    def check():
        for _ in range(90):
            states = [info(role)["State"] for role in APPS]
            if all(s["Running"] and s.get("Health",{}).get("Status","healthy")=="healthy" for s in states):
                with urlopen("http://127.0.0.1:8080/readyz",timeout=4) as response:
                    assert response.status == 200
                break
            time.sleep(1)
        else:
            raise AssertionError("services did not become ready")
        for name in APPS:
            assert info(name)["RestartCount"] == 0 and row(name)[2] == site.args["IMAGE"]
            assert compose("ps","-q",name).decode().strip() == row(name)[0]
        assert [row(n) for n in DATA] == original
        site.online(version)

    original = [row(n) for n in DATA]
    assert compose("version","--short").decode().strip().removeprefix("v") == "5.7.0"
    compose("config","--quiet")
    services = set(compose("config","--services").decode().splitlines())
    assert set(APPS+DATA) <= services
    assert services == set(json.loads(compose("config","--format","json"))["services"])
    hashes = dict(line.split() for line in compose("config","--hash","*").decode().splitlines())
    for name in DATA:
        assert hashes[name] == info(name)["Config"]["Labels"]["com.docker.compose.config-hash"]
        ref = compose("config","--images",name).decode().strip()
        assert json.loads(invoke("docker","image","inspect",ref))[0]["Id"] == row(name)[2]
    check()
    assert all(("saintvision-"+n).encode() in invoke("bash","deploy/release/pc3-services.sh","ps") for n in APPS)
    status = compose("ps","--format","json",*APPS)
    parsed = [json.loads(line) for line in status.splitlines()]
    assert {s["Service"] for s in parsed if s["State"]=="running"} == set(APPS)
    compose("ps",*APPS)
    compose("logs","--no-color","--tail","20",*APPS)
    print("REAL_CONFIG_STATUS_LOGS_OK",flush=True)
    compose("run","--rm","--no-deps","-T","--pull","never","observer","python","-B","-m","inv.observer_worker","--release","--check")
    overlay = Path("/root/compose-proof")
    overlay.mkdir(mode=0o700)
    cafile = Path("/etc/ssl/certs/ca-certificates.crt")
    invoke("env","INV_UPLOAD_CA_BUNDLE="+str(cafile),"INV_UPLOAD_PROOF_DIR="+str(overlay),
           "docker","compose","--project-name","second","-f","docker-compose.prod.yml",
           "-f","deploy/release/pc3-upload-client.compose.yml","run","--no-deps","--pull","never","--rm","-T",
           "control-plane","python","-B","-c","from pathlib import Path; assert Path('/run/upload-trust/ca.pem').is_file()")
    print("REAL_ONE_OFF_AND_OVERLAY_OK",flush=True)
    compose("stop","control-plane")
    assert info("control-plane")["State"]["Status"] == "exited"
    compose("up","-d","--no-build","--pull=never","--no-deps","control-plane")
    check()
    for _ in range(2):
        old = {n:row(n) for n in APPS}
        compose("up","-d","--no-deps","--no-build","--pull","never","--force-recreate","control-plane")
        assert row("control-plane")[0] != old["control-plane"][0]
        assert all(row(n)==old[n] for n in APPS[1:])
        check()
    print("REAL_RECREATE_ONLY_API_TWICE_OK",flush=True)
    compose("stop","worker","observer")
    assert all(info(n)["State"]["Status"]=="exited" for n in APPS[1:])
    compose("start","observer")
    assert info("observer")["State"]["Running"]
    compose("stop","observer")
    compose("stop",*APPS)
    assert all(info(n)["State"]["Status"]=="exited" for n in APPS)
    compose("up","-d","--no-build","--pull=never","--no-deps","--wait","--wait-timeout","90",*DATA)
    compose("up","-d","--no-build","--pull=never","--no-deps",*APPS)
    check()
    compose("restart",*APPS)
    check()
    print("REAL_RESTART_WITH_DATA_UNCHANGED_OK",flush=True)
    site.r.put(Path("/root/compose-final.env"), env.read_bytes())
