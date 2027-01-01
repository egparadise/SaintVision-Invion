"""Hosted runner only, synthetic fleet on loopback. NB-175c access constraints."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from node_transition_approval import TRUST, digest

BASE=Path("/root/relay")
HOME=Path("/home/sv-relay")
AUTH=HOME/".ssh/authorized_keys"
IDENT=TRUST/"release-cp.identity"
KNOWN=TRUST/"release-cp.known_hosts"
PROGRAM=Path("/opt/saintvision/s14-measure")
RULE=Path("/etc/sudoers.d/saintvision-s14-measure")
PORT=22445


def run(*args):
    subprocess.run(args,check=True,timeout=20,stdout=subprocess.DEVNULL)


def probe(name, expected, *, command="measure-first-release", addr="127.0.0.1", known=KNOWN):
    p=subprocess.run(["ssh","-F","/dev/null","-T","-oBatchMode=yes","-oHostKeyAlias=release-control",
        "-oGlobalKnownHostsFile=/dev/null","-oUserKnownHostsFile="+str(known),"-oStrictHostKeyChecking=yes",
        "-oIdentitiesOnly=yes","-oIdentityAgent=none","-i",IDENT,"-p",str(PORT),"-b",addr,
        "sv-relay@127.0.0.1",command],capture_output=True,timeout=15)
    if p.returncode != expected:
        log=(BASE/"cp.log").read_text()
        print("sshd diagnostics", [t for t in ("Permission denied","bad ownership","expired","Accepted publickey","account is locked","bad key options","not allowed","Authentication refused","Could not open","invalid user") if t in log],AUTH.stat().st_mode,flush=True)
    assert p.returncode==expected and not p.stdout,(name,p.returncode)
    if expected==255:
        assert (b"Host key verification failed" if name=="wrong-host" else b"Permission denied") in p.stderr
    print("S14_SSH refused",name,p.returncode,flush=True)


def start(cycle,commits):
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_ACTIONS"]=="true"
    assert not HOME.exists() and not PROGRAM.exists() and not RULE.exists() and not IDENT.exists()
    run("useradd","-M","-s","/bin/sh","sv-relay")
    AUTH.parent.mkdir(mode=0o755,parents=True)
    HOME.chmod(0o755)
    AUTH.parent.chmod(0o755)
    original='restrict,command="/bin/false" '+(BASE/"client.pub").read_text()
    AUTH.write_text(original)
    AUTH.chmod(0o644)
    run("ssh-keygen","-q","-t","ed25519","-N","","-f",IDENT)
    run("ssh-keygen","-q","-t","ed25519","-N","","-f",BASE/"cp")
    KNOWN.write_text("release-control "+" ".join((BASE/"cp.pub").read_text().split()[:2])+"\n")
    wrong=BASE/"other-host"
    wrong.write_text("release-control "+" ".join((BASE/"server.pub").read_text().split()[:2])+"\n")
    config=BASE/"control.conf"
    config.write_text(f"""ListenAddress 127.0.0.1
Port {PORT}
HostKey /root/relay/cp
PidFile /root/relay/cp.pid
AuthorizedKeysFile .ssh/authorized_keys
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers sv-relay
UsePAM yes
DisableForwarding yes
LogLevel VERBOSE
""")
    run("/usr/sbin/sshd","-E",BASE/"cp.log","-f",config)
    batch=digest((cycle.bundle/"batch.json").read_bytes())
    end=int(time.time())+1800
    key=IDENT.with_name(IDENT.name+".pub").read_text().split()[1]
    def line(t):
        local=datetime.fromtimestamp(t).strftime("%Y%m%d%H%M%S")
        return (f'restrict,from="127.0.0.1",expiry-time="{local}",command="[ \\"$SSH_ORIGINAL_COMMAND\\" = measure-first-release ] '
                f'&& exec /usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C sudo -n {PROGRAM}" ssh-ed25519 {key} sv-s14-{batch}\n')
    tree=BASE/"tree"
    for root in ("services/control-plane/src","src"):
        shutil.copytree(root,tree/root)
    cli=Path("/opt/saintvision/normal/deploy/lan/node_first_release_cli.py")
    shutil.copytree(cycle.pilot.parents[1],cli.parents[2])
    from node_transition_approval import secure
    for directory in (cli.parents[2],cli.parents[2]/"tools",cli.parent):
        secure(directory)
    invocation=shlex.join([sys.executable,"-B",str(cli),"serve","--state",str(cycle.state),"--batch",str(cycle.bundle),"--commits",str(commits)])
    PROGRAM.write_text(f'''#!/bin/sh
# {batch}
set -eu
[ "$#" -eq 0 ] || exit 1
left=$(( {end} - $(date -u +%s) )); [ "$left" -gt 0 ] || exit 1
exec /usr/bin/env -i HOME=/root PATH=/usr/bin:/bin PYTHONPATH={tree}/services/control-plane/src:{tree}/src /usr/bin/timeout --foreground "$left" {invocation}
''')
    PROGRAM.chmod(0o700)
    RULE.write_text(f'sv-relay ALL=(root) NOPASSWD: {PROGRAM} ""\n')
    RULE.chmod(0o440)
    run("visudo","-cqf",RULE)
    AUTH.write_text(original+line(time.time()-60))
    probe("expired",255)
    AUTH.write_text(original+line(end))
    probe("other-command",1,command="measure-other")
    probe("other-source",255,addr="127.0.0.2")
    probe("wrong-host",255,known=wrong)
    return original,line(end)


def finish(original,entry):
    assert AUTH.read_text()==original+entry
    AUTH.write_text(AUTH.read_text().replace(entry,""))
    assert AUTH.read_text()==original
    probe("removed",255)
    RULE.unlink()
    PROGRAM.unlink()
    print("S14_SSH five issued, original line preserved",flush=True)


def confirm(scope):
    import json
    import re
    cmd=["ssh","-F","/dev/null","-T","-oBatchMode=yes","-oHostKeyAlias=release-control",
        "-oGlobalKnownHostsFile=/dev/null","-oUserKnownHostsFile="+str(KNOWN),"-oStrictHostKeyChecking=yes",
        "-oIdentitiesOnly=yes","-oIdentityAgent=none","-i",IDENT,"-p",str(PORT),
        "sv-relay@127.0.0.1","measure-first-release"]
    data=(json.dumps(scope)+'\n"measure"\n"close"\n').encode()
    proc=subprocess.run(cmd,input=data,capture_output=True,timeout=20)
    if not proc.stdout:
        print("SSH failure",proc.returncode,[v for v in ("sudo:", "not found","Permission denied","First finalization release refused","ModuleNotFoundError","ImportError","No such file","bad interpreter","password is required","LD_LIBRARY_PATH","shared libraries") if v.encode() in proc.stderr],flush=True)
        assert proc.stdout==b""
        line=PROGRAM.read_text().splitlines()[-1].split()
        start=line.index("/usr/bin/timeout")
        py=line[start+3]
        env=dict(x.split("=",1) for x in line[3:start])
        args=line[start+6:]
        trace='''import sys, pathlib
sys.path.insert(0,str(pathlib.Path(sys.argv[1]).parent))
import node_first_release_cli as cli
from types import SimpleNamespace
cli.serve(SimpleNamespace(state=pathlib.Path(sys.argv[4]),batch=pathlib.Path(sys.argv[6]),commits=pathlib.Path(sys.argv[8])))'''
        diag=subprocess.run([py,"-B","-c",trace,line[start+5],*args],env=env,input=data,capture_output=True,timeout=20)
        print("CP diagnostic",diag.returncode,re.findall(rb'File ".*?/([a-z_]+.py)", line ([0-9]+)',diag.stderr),re.findall(rb"ModuleNotFoundError: No module named '([a-zA-Z_.]+)'",diag.stderr),flush=True)
        raise AssertionError("no signed-scope measurement")
