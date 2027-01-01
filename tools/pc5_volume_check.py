"""Field gate. Never opens the real node volume. Ready checks the daemon separately."""
import argparse
import json
import re
import secrets
import subprocess
import sys

from pc5_manager import engine
from node_transition_approval import HEX, require

LABEL = "ai.saintvision.pc5.probe"
WRITE = """import os
os.mkdir('/v/state',0o755)
os.chmod('/v/state',0o755)
with open('/v/state/probe','xb') as out:
    out.write(os.urandom(64))
    os.fchmod(out.fileno(),0o400)
    os.fchown(out.fileno(),1000,1000)
    out.flush()
    os.fsync(out.fileno())
"""
READ = """import os,hashlib,stat
p='/v/probe'
s=os.lstat(p)
if not (s.st_uid==s.st_gid==1000 and s.st_mode==stat.S_IFREG|0o400 and s.st_size==64
        and os.statvfs('/v').f_flag & os.ST_RDONLY): raise ValueError()
print(hashlib.sha256(open(p,'rb').read()).hexdigest())
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("before","after","ready"))
    parser.add_argument("--image", required=True)
    parser.add_argument("--node-image")
    parser.add_argument("--proof")
    parser.add_argument("--port",type=int)
    args = parser.parse_args()
    require(re.fullmatch("sha256:[a-f0-9]{64}", args.image), "approved manager image ID required")
    def docker(*args):
        return subprocess.run([*engine(), *args], capture_output=True, check=True, timeout=45,
                              stdin=subprocess.DEVNULL).stdout.decode("utf8").strip()
    def version():
        values = docker("version","--format","{{.Client.Version}} {{.Server.Version}} {{.Server.APIVersion}}").split()
        require(len(values)==3 and min(int(v.split(".")[0]) for v in values[:2]) >= 26
                and tuple(map(int,values[2].split("."))) >= (1,45), "Docker 26+ and API 1.45 required")
        return values
    ready = args.action == "ready"
    if ready:
        import pc5_ready as gate
        require(args.node_image and re.fullmatch("sha256:[0-9a-f]{64}",args.node_image)
                and args.node_image!=args.image,"approved node image required")
        backend = gate.prepare(docker,args.port)
    versions = version()
    if not ready:
        print("Docker client, server, API", *versions)
    before = args.action != "after"
    if before:
        require(not args.proof, "unexpected proof")
        token = secrets.token_hex(32)
    else:
        token, expected = args.proof.split(".")
        require(HEX.fullmatch(token) and HEX.fullmatch(expected), "invalid proof")
    name = "sv-pc5-probe-"+token
    if before:
        require(name not in docker("volume", "ls", "-q").splitlines(), "probe name already present")
        require(docker("volume","create","--driver","local","--label",LABEL+"="+token,name)==name,
                "probe creation failed")
    def inspect():
        v, = json.loads(docker("volume","inspect",name))
        require(v["Name"]==name and v["Driver"]=="local" and v["Scope"]=="local"
                and v["Options"] in (None,{}) and v["Labels"]=={LABEL:token}
                and v["Mountpoint"]=="/var/lib/docker/volumes/"+name+"/_data", "unexpected probe volume")
    def run(options, script):
        inspect()
        return docker("run","--rm","--network=none","--pull=never","--read-only","--security-opt=no-new-privileges",
                      "--cap-drop=ALL",*options,"--entrypoint","/usr/local/bin/python",args.image,"-I","-B","-c",script)
    mount = "type=volume,source="+name+",target=/v,volume-nocopy"
    if before:
        run(["--cap-add=CHOWN","--mount",mount],WRITE)
    actual = run(["--user=1000:1000","--mount",mount+",volume-subpath=state,readonly"], READ)
    require(HEX.fullmatch(actual), "probe read failed")
    if ready:
        group = gate.check_socket(run)
        down, up = gate.restart(docker, args.image, LABEL, token, backend)
        require(version() == versions and gate.check_socket(run) == group, "runtime changed")
        expected = actual
        actual = run(["--user=1000:1000","--mount",mount+",volume-subpath=state,readonly"], READ)
    if before and not ready:
        print("Restart Desktop. Then run on PC5:")
        print("python tools/pc5_volume_check.py after --image",args.image,"--proof",token+"."+actual)
    else:
        require(actual == expected, "volume data changed")
        inspect()
        require(docker("volume","rm",name)==name, "probe cleanup failed")
        if ready:
            from pc5_probe import prove
            seconds = prove(docker,args.image,args.node_image,args.port,backend[1])
            print("PC5_NODE_PROBE_OK", seconds, "seconds synthetic-mTLS")
            print("PC5_READY_OK", down, up, *versions, "updates=off socket=ok restart=no volume=ok")
        else:
            print("PC5 disposable volume persistence verified and probe removed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("PC5 volume unconfirmed. Do not found.",type(exc).__name__,file=sys.stderr)
        sys.exit(1)
