"""Construct the hosted maintenance fixture and run the first three-node transition."""
import json
import os
from pathlib import Path
import secrets
import hashlib
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit

import psycopg
from psycopg import sql

from five_fleet_bootstrap import ROOT, prepare_hosted, private_write
from five_fleet_commands import FleetCommands
from five_fleet_install import install
from five_fleet_measurements import continuity, measure
from five_fleet_regular_cycle import publish_json
from five_fleet_renew_stage import publish_control_view
from node_transition_approval import TRUST
from node_workspace_profile_digest import fingerprint
from node_writer_window import PURPOSE, inspect_stopped
from datetime import datetime, timedelta, timezone
from cryptography.hazmat.primitives import serialization
from package_normal_renewal import package


def prepare_services(request, home, binaries):
    TRUST.mkdir(exist_ok=False, parents=True, mode=0o755)
    for name in ("operator.pub", "operator.spki-sha256", "login-ca.pem"):
        private_write(TRUST/name, (home/"bootstrap-trust"/name).read_bytes())
    private_write(TRUST/"enrollment-adapter.sha256",hashlib.sha256(Path(binaries["cp"]).read_bytes()).hexdigest().encode())
    for name, path in binaries.items():
        private_write(TRUST/"executables"/name, Path(path).read_bytes())
    for slot, node in request["nodes"].items():
        mount = TRUST/"device-views"/slot
        mount.mkdir(mode=0o755, parents=True)
        subprocess.run(["mount","--bind",node["config"],mount], check=True)
        subprocess.run(["mount","-o","remount,bind,ro",mount], check=True)
    profile = dict(version=request["execution"]["profileVersion"],images=[request["execution"]["imageDigest"]],
                   executables=[request["execution"]["executable"]])
    scope = TRUST/"workspace-profiles"/request["tenant"]/request["epoch"]
    source = scope/"synthetic-workspace.json"
    private_write(source,json.dumps({"workspace":{"profile":profile}}).encode())
    private_write(scope/"source.path",os.fsencode(source))
    private_write(scope/"baseline.sha256",fingerprint(dict(default=profile,destinations=[])).encode())
    # This one-shot writer is exclusive to the disposable database. It does a real
    # INSERT under its own login. The adapter inspects its exit and live connections.
    login = "fixture_writer_"+request["runId"]
    password=secrets.token_urlsafe(32)
    connection=request["database"]["dsn"]
    with psycopg.connect(connection,autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
        conn.execute("CREATE TABLE public.fixture_writer_sample (login name NOT NULL)")
        conn.execute(sql.SQL("GRANT INSERT ON public.fixture_writer_sample TO {}").format(sql.Identifier(login)))
        from install_transition_guards import install as install_guards
        owner = "fixture_ledger_" + request["runId"]
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(owner)))
        dbname = conn.execute("SELECT current_database()").fetchone()[0]
        conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(sql.Identifier(dbname),sql.Identifier(owner)))
        install_guards(conn,owner)
    name = "sv5h-"+request["runId"]+"-maintenance-writer"
    env = dict(os.environ,PGPASSWORD=password)
    subprocess.run(["docker","run","--network","host","--name",name,"-e","PGPASSWORD","postgres:16",
                    "psql","-X","-v","ON_ERROR_STOP=1","-h","127.0.0.1","-p",str(urlsplit(connection).port),
                    "-U",login,"-d","postgres","-c","INSERT INTO public.fixture_writer_sample VALUES(current_user)"],
                   env=env,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    with psycopg.connect(connection) as conn:
        if conn.execute("SELECT login FROM public.fixture_writer_sample").fetchall() != [(login,)]:
            raise ValueError("disposable writer was not observed")
    window = TRUST/"writer-windows"/request["tenant"]/request["epoch"]/"stopped.json"
    evidence = dict(purpose=PURPOSE, expires=(datetime.now(timezone.utc)+timedelta(hours=4)).isoformat(),
                    tenant=request["tenant"], epoch=request["epoch"], writers={name:inspect_stopped(name)}, logins=[login])
    raw = json.dumps(evidence).encode()
    operator = serialization.load_pem_private_key((home/"offline"/"approval.key").read_bytes(),
                                                  (home/"offline"/"approval.password").read_bytes())
    private_write(window,raw)
    private_write(window.with_suffix(".sig"),operator.sign(PURPOSE.encode()+b"\0"+raw))


def run(request):
    if request["command"]!="three-transition" or request["stageIndex"]!=1:
        raise ValueError("invalid initial stage")
    root = Path(request["workspace"])
    home = root/"operator"
    binary = Path(request["binaries"]["current"])
    binaries = {slot:binary for slot in request["nodes"]}
    binaries["cp"] = ROOT/"tools/node_transition.py"
    initial = prepare_hosted(request,binaries)
    continuity(request,home/"state")
    prepare_services(request,home,binaries)
    from five_fleet_preservation import preserve_fixture
    with psycopg.connect(request["database"]["dsn"]) as conn:
        preserve_fixture(request, conn)
    from five_fleet_containment import change_gate
    change_gate(request["database"]["dsn"],request["tenant"],request["epoch"],"kill")
    from five_fleet_backup import recovery_set
    recovery_set(request, create=True)
    tar = home/"normal.tar"
    package(Path(os.environ["TRANSITION_OPERATING_CHECKOUT"]),tar)
    with tarfile.open(tar) as src:
        src.extractall(home/"normal",filter="data")
    commands = FleetCommands(root,home/"normal/tools",binaries["cp"])
    commands.switch_three(initial,lambda slot:install(request,slot,initial))
    publish_control_view(home,root)
    continuity(request,home/"state")
    return dict(schemaVersion="node-five-fleet-stage-output:1",stage=request["command"],status="PASS",nodes=measure(request)[1])


if __name__ == "__main__":
    request=json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),run(request))
