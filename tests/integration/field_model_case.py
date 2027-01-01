"""Disposable Linux only. Paste unchanged commands into an interactive PTY."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import signal
from types import SimpleNamespace

import pytest

from inv.app import create_app
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.observation import NodeObservation
from inv.model_manifest import canonical
from inv.model_retry import ModelRetryStore
from inv.object_store import ObjectStoreRegistry, LocalObjectStore
from inv.workspace_api import WorkspaceAPI
from test_model_node import (model_node, model_extra, first, remote, node_runtime,
                             storage, approval, count, active)
from tools.on_site_evidence import Site

FIX = Path(__file__).resolve().parents[1] / "fixtures"
BLOCKS = json.loads((FIX / "model_blocks.json").read_text())


@pytest.fixture
def field():
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        d = Path(folder)
        file = shutil.copy(FIX / "shell_blocks.py", d)
        (d / "blocks.json").write_text('{"blocks":{}}')
        spec = importlib.util.spec_from_file_location("shell_blocks", file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        shells = []
        values = dict(REPO=Path.cwd(), PRIVATE=d, APPROVED_SHA=subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True).strip())

        def terminal():
            sh = mod.Shell()
            shells.append(sh)

            def run(key, answer=None, *, ok=True, blanks=False, crlf=False, **kw):
                print("Pasting block", key, flush=True)
                src = BLOCKS[key]
                args = {**values, **kw}
                for name in re.findall(r"<([A-Z_]+)>", src):
                    src = src.replace("<" + name + ">", str(args[name]))
                if blanks:
                    for name in re.findall(r"<([A-Z_]+)>", BLOCKS[key]):
                        empty = src.replace(name+"='"+str(args[name])+"'", name+"=''")
                        assert empty != src
                        rc, _ = sh.paste(empty, limit=4)
                        assert rc not in (None, 0), (key, name, rc)
                if crlf:
                    src = src.replace("\n", "\r\n")
                if answer == "\x03":
                    rc, out = sh.paste(src, answer, raw=True, limit=3)
                    assert "EXIT 130" in out, (key, rc, out[-150:])
                    return
                rc, out = sh.paste(src, answer, limit=12)
                assert rc is not None and (rc == 0) == ok, (key, rc, out[-220:])
                if answer and ok:
                    assert re.search("RETYPE [0-9]{4}: ", out), key
                    out = out.split("RETYPE ")[-1]
                return out

            run("T0")
            run("T1")
            return sh, run
        try:
            yield d, values, terminal
        finally:
            for sh in reversed(shells):
                os.close(sh.fd)
                if os.waitpid(sh.pid, os.WNOHANG) == (0, 0):
                    try:
                        os.kill(sh.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    os.waitpid(sh.pid, 0)


@pytest.mark.parametrize("model_node", ["http"], indirect=True)
def test_model_paste(field, model_node):
    import uvicorn

    journey(field, model_node, [model_node])


def journey(field, a, workers):
    import uvicorn
    d, values, terminal = field
    cert = d / "chain.pem"
    key = d / "private.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-subj", "/CN=localhost", "-days", "1", "-addext",
                    "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert],
                   check=True, capture_output=True)
    tokens = SimpleNamespace(tenant_id=a.e.tenant, verify=lambda actor: SimpleNamespace(
        principal=a.people[actor], expires_at="2030-01-01T00:00:00Z"), _keys=lambda: None)
    app = create_app(a.e.db, tokens, workspace=WorkspaceAPI(a.e.db, a.working, a.runtime),
                     model_retry=ModelRetryStore(a.e.db, a.verifier),
                     object_stores=ObjectStoreRegistry([LocalObjectStore(a.storage.provider)]))
    worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.storage.provider)
    server = uvicorn.Server(uvicorn.Config(app, ssl_keyfile=str(key), ssl_certfile=str(cert),
                                            access_log=False, log_level="error"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        values.update(M_ORIGIN=f"https://127.0.0.1:{sock.getsockname()[1]}", M_CA=cert,
                      M_PROJECT=a.e.project, TENANT=a.e.tenant, WORKSPACE=a.workload["workspaceId"],
                      IMAGE=a.workload["imageDigest"], NODE=a.e.node, MODEL=a.body["modelId"],
                      VER=a.body["version"], HASH=values.get("HASH") or hashlib.sha256(canonical(a.body)).hexdigest(),
                      REG="none", PARENT="first")
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            actors = []
            for actor in ["requester", "alice", "bob"]:
                header = d / actor
                header.write_text("Authorization: Bearer " + actor + "\n")
                header.chmod(0o600)
                _, run = terminal()
                assert "MODEL_READY" in run("103", M_HEADER=header, blanks=not actors)
                actors.append(run)
            run, alice, bob = actors
            for generation in [1, 2, 0]:
                target = workers[-1] if generation == 2 else a
                values["NODE"] = target.e.node
                values.update(WORKLOAD=new_id("wld"), KEY=new_id("wld"))
                if generation == 1:
                    run("104", "wrong", ok=False, blanks=True)
                    run("104", "\x03")
                    assert count(a, "model_run_inputs") == 0
                NodeObservation(a.e.db, a.client).poll(target.node)
                out = run("104", target.e.node, crlf=generation == 1)
                row = json.JSONDecoder().raw_decode(out[out.index("{"):])[0]
                values.update(RUN=row["run"], APPROVAL=row["approval"], DIGEST=row["digest"])
                rid, aid = row["run"], row["approval"]
                assert rid in run("104", target.e.node)
                if not generation:
                    run("109", "wrong", ok=False, blanks=True)
                    assert "cancelled" in run("109", rid)
                    assert active(a) == 0
                    break
                assert row["generation"] == generation
                alice("105", "wrong", ok=False, blanks=generation == 1)
                alice("105", aid)
                run("106", ok=False, blanks=generation == 1)
                bob("105", aid)
                NodeObservation(a.e.db, a.client).poll(target.node)
                run("106", "wrong", ok=False)
                assert "accepted" in run("106", rid)
                assert worker.once(a.e.tenant) == "stopped"
                assert active(a) == 0
                status = run("107", blanks=generation == 1)
                if generation == 1:
                    values["NODE"] = workers[-1].e.node
                    NodeObservation(a.e.db, a.client).poll(workers[-1].node)
                    assert "failed" in status and "MANUAL_RETRY_READY" in run("108", blanks=True)
                    values["PARENT"] = rid
                else:
                    assert "ANSWER 7" in status and count(a, "approval_votes") == 4
                    assert Site(a.e.owner, a.e.tenant).retried(values["PARENT"], rid)
                    values["PARENT"] = "first"
        finally:
            server.should_exit = True
            thread.join(5)


def test_config_paste(field):
    d, values, terminal = field
    py = Path("/opt/saintvision/venv/bin/python")
    subprocess.run(["sudo", "install", "-d", "-o", str(os.getuid()), py.parent], check=True)
    py.symlink_to(sys.executable)
    sh, run = terminal()
    (d / "chain").write_text("test")
    (d / "authority.json").write_text("{}")
    for flag in [0, 1]:
        (d / str(flag)).write_text(f"INV_CONFIG_VOLUME=api{flag}\nINV_WORKER_CONFIG_VOLUME=worker{flag}\n"
                                  f"INV_RELEASE_COMPOSE_PROJECT=fixture\nINV_LOCAL_MODELS={flag}\n"
                                  f"INV_UPLOAD_TLS=1\nINV_UPLOAD_CA_BUNDLE={d}/chain\nINV_UPLOAD_PROOF_DIR={d}\n")
    (d / "receipt").write_text("synthetic")
    values.update(MODE="on", CURRENT=d / "0", TARGET=d / "1", RECEIPT=d / "receipt",
                  ACTION="apply", DIR="fixture", WANT_TLS="1")
    # Command spies stand in for installed PC services, preserving subshell state via a file.
    rc, _ = sh.paste(r"""
export INV_UPLOAD_TLS=0
echo 0 >"$PRIVATE/live"
bash() {
  [[ $1 == deploy/release/pc3-services.sh ]] || return 2
  case $2 in
    preflight) echo 'Data recreation not required.';;
    up) [[ $INV_RELEASE_EXECUTE == 1 ]] && echo "$INV_LOCAL_MODELS" >"$PRIVATE/live";;
    *) return 2;;
  esac
}
docker() {
  local n="$(cat "$PRIVATE/live")"
  case "$1 $2" in
    "volume inspect") [[ $3 =~ ^(worker|api)[01](-observer)?$ ]];;
    "exec saintvision-control-plane") shift 2; "$@";;
    "inspect saintvision-"*)
      jq -cn --arg n "$n" --arg base "$PRIVATE" '[{State:{Running:true},Config:{Labels:{"com.docker.compose.project":"fixture"}},Mounts:([{Source:($base+"/chain"),Destination:"/run/upload-trust/ca.pem",RW:false},{Source:$base,Destination:"/run/upload-proof",RW:false},{Name:("api"+$n),Destination:"/run/saintvision",RW:false},{Name:("worker"+$n),Destination:"/run/saintvision-worker",RW:false},{Name:("worker"+$n+"-observer"),Destination:"/run/saintvision-observer",RW:false}] + (if $n=="1" then [{Source:"/var/lib/saintvision/models",Destination:"/var/lib/saintvision/models",RW:false}] else [] end))}]';;
    *) return 2;;
  esac
}
""")
    assert rc == 0
    run("100")
    for change in ("", "INV_UPLOAD_TLS=0", "INV_UPLOAD_TLS=1\nINV_OTHER=1"):
        (d / "bad").write_text((d / "1").read_text().replace("INV_UPLOAD_TLS=1", change))
        run("101", TARGET=d / "bad", ok=False)
    run("101", WANT_TLS="0", ok=False)
    assert (d / "live").read_text().strip() == "0"
    assert "CHECKED" in run("101", ACTION="check", blanks=True)
    run("101", "wrong", ok=False)
    assert (d / "live").read_text().strip() == "0"
    assert "SWITCHED" in run("101", "api1")
    run("101", ok=False)
    token = d / "token"
    token.write_text("synthetic\n")
    token.chmod(0o600)
    values.update(MODEL=new_id("mdl"), PROJECT=new_id("prj"), KEY="synthetic-key", TOKEN=token)
    rc, _ = sh.paste(r"""
eval "$(declare -f docker | sed '1s/docker/original_docker/')"
docker() {
  if [[ "$1 $2" == "exec -i" ]]; then
    [[ "$3 $4 $5" == "saintvision-control-plane python /app/tools/register_model_replicas.py" ]] || return 2
    read -r value && [[ $value == synthetic ]] || return 2
    if [[ -f $PRIVATE/fault ]]; then cat "$PRIVATE/fault" >&2; return 1; fi
    jq -cn --arg m "${11}" '{modelId:$m,version:"1.0.0",manifestHash:("f"*64),verified:true,nodeIds:[("nod_"+("B"*26)),("nod_"+("C"*26)),("nod_"+("D"*26)),("nod_"+("E"*26))],sourceRunId:("run_"+("A"*26))}'
  else original_docker "$@"; fi
}
""")
    assert rc == 0
    run("102", "wrong", ok=False, blanks=True)
    for status, action in [("recovery_pending", "repeat_original_key"), ("aborted_released", "register_new_key")]:
        (d/"fault").write_text(json.dumps(dict(status=status, nextAction=action, missingReceipts=int(status=="recovery_pending"))))
        assert action in run("102", values["MODEL"], ok=False)
        assert not list(d.glob("model.*/registration.json"))
    (d/"fault").unlink()
    run("102", values["MODEL"])
    folder, = [p.parent for p in d.glob("model.*/registration.json")]
    assert (folder / "registration.key").read_text().strip() == values["KEY"]
    assert json.loads((folder / "registration.json").read_text())["modelId"] == values["MODEL"]
    values.update(MODE="off", CURRENT=d / "1", TARGET=d / "0")
    assert "CHECKED" in run("101", ACTION="check")
    assert "SWITCHED" in run("101", "api0")

from model_import_trial import business, prepare
from copy import copy
import test_model_node as model


def test_signed_paste(field, first, business, tmp_path, request):
    d, values, terminal = field
    a = first
    workers = [a]
    for slot in range(1, 4):
        parent = copy(a)
        parent.path = a.path / f"other-{slot}"
        parent.path.mkdir(mode=0o700)
        extra = model.model_extra.__wrapped__(parent, SimpleNamespace(param=True))
        workers.append(next(extra))
        request.addfinalizer(extra.close)
    config = prepare(a, workers, tmp_path)
    for worker in workers:
        NodeObservation(a.e.db, a.client).poll(worker.node)
        if worker is not a:
            a.runtime.destinations[worker.e.node] = worker.runtime
    token = d/"token"
    token.write_text(a.jwt.token("importer")+"\n")
    token.chmod(0o600)
    values.update(MODEL=a.body["modelId"], PROJECT=a.e.project, KEY="synthetic-key", TOKEN=token)
    # Map only the container boundary. The executable, stdin and argument list are real.
    shim = d/"env"
    import shlex
    shim.write_text("".join("export "+k+"="+shlex.quote(str(v))+"\n" for k,v in dict(
        INV_BUSINESS_DSN=business, INV_RUNTIME_DSN=a.e.runtime, INV_RECOVERY_EPOCH=a.e.epoch,
        CFG=config, PYTHONPATH=os.environ["PYTHONPATH"], PY=sys.executable).items()))
    shim.chmod(0o600)
    sh, run = terminal()
    rc, _ = sh.paste(r"""
docker() (
  [[ "$1 $2 $3 $4 $5 $6 $7" == "exec -i saintvision-control-plane python /app/tools/register_model_replicas.py --config /run/saintvision/api.json" ]] || exit 2
  shift 7
  source "$PRIVATE/env"
  cd "$REPO"
  "$PY" tools/register_model_replicas.py --config "$CFG" "$@"
)
""")
    assert rc == 0
    run("102", values["MODEL"], crlf=True)
    result, = d.glob("model.*/registration.json")
    row = json.loads(result.read_text())
    assert row["nodeIds"] == sorted(w.e.node for w in workers)
    values["HASH"] = row["manifestHash"]
    journey(field, a, workers)
