"""Check a disposable sibling on the fixed Linux engine. No real journal mount."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

FIXED = "sv-pc5-fixed"
LABEL = "ai.saintvision.record-trial"
COMMON = ["run", "--rm", "--pull=never", "--read-only", "--network=none",
          "--cap-drop=ALL", "--security-opt=no-new-privileges",
          "--memory=128m", "--cpus=0.5", "--pids-limit=64"]
INIT = """
import os
os.mkdir('/v/config', 0o755)
os.mkdir('/v/config/state', 0o755)
os.mkdir('/v/config/state/journal', 0o700)
dev = os.stat('/v/config/state/journal').st_dev
os.chmod('/v/config/state', 0o700)
os.chown('/v/config/state/journal', 1000, 1000)
os.chown('/v/config/state', 1000, 1000)
with open('/v/config/key','xb') as f:
    f.write(os.urandom(32))
    os.fchmod(f.fileno(),0o444)
print(dev)
"""
VERIFY = """
import os,stat,json
p='/v/config/state/journal/identity.json'
s=os.lstat(p)
if not (s.st_uid==s.st_gid==1000 and s.st_mode==stat.S_IFREG|0o600 and s.st_nlink==1
        and json.load(open(p))==dict(Tenant='trial',Node='trial',Epoch='trial')):
    raise ValueError()
print(s.st_dev)
"""


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def docker(*args):
    if os.name == "nt":
        cmd = [str(Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin/docker.exe"),
               "--host=npipe:////./pipe/dockerDesktopLinuxEngine"]
    else:
        cmd = ["/usr/bin/docker", "--host=unix:///var/run/docker.sock"]
    result = subprocess.run([*cmd, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if result.returncode:
        if b"NODE-0013" in result.stderr:
            raise ValueError("NODE-0013 기록 생성, 공개 또는 동기화 실패")
        raise ValueError("Docker 작업 또는 시험 노드 실행 실패")
    return result.stdout.decode("utf-8").strip()


def environment(args):
    raw = docker("info", "--format", "{{.ID}} {{.OSType}} {{.DockerRootDir}} {{json .SecurityOptions}}")
    engine, platform, root, security = raw.split(" ", 3)
    need(engine and platform=="linux" and "name=seccomp,profile=builtin" in json.loads(security),
         "Linux 엔진과 기본 seccomp 확인 필요")
    if args.slot=="node5":
        need(root=="/var/lib/docker", "Docker 저장 위치 불일치")
    for image in (args.node, args.manager) if args.slot=="node5" else (args.node,):
        need(re.fullmatch(r"sha256:[a-f0-9]{64}", image) and
             docker("image","inspect","--format","{{.Id}}",image)==image, "승인 이미지 불일치")
    return engine, root, security


def run_node(args, mounts):
    for _ in range(2):
        result = docker(*COMMON, "--user=1000:1000", *mounts, args.node, "--recover",
                        "--state","/state/journal","--public-key","/config/key",
                        "--tenant","trial","--node","trial","--epoch","trial",
                        "--profile","trial","--image","trial","--executable","/probe")
        need(json.loads(result)==[], "빈 시험 폴더의 복구 결과 불일치")


def linux(args):
    need(os.name=="posix" and os.geteuid()==0, "Linux root 창 필요")
    top = Path("/srv/saintvision-node")
    slot = top/args.slot
    journal = slot/"config/state/journal"
    def locate():
        parent = top if os.path.lexists(top) else top.parent
        for part in (top.parent, parent):
            st = part.lstat()
            need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,
                 "시험 폴더 상위 경로 불일치")
        if args.check=="prepare":
            need(not os.path.lexists(slot), "기존 노드 경로 발견")
        else:
            for part in (slot, slot/"config", slot/"config/state", journal):
                st = part.lstat()
                need(stat.S_ISDIR(st.st_mode) and st.st_dev==parent.stat().st_dev,
                     "저널 경로 또는 장치 번호 불일치")
            need(st.st_uid==1000 and stat.S_IMODE(st.st_mode)==0o700, "기록 폴더 권한 불일치")
            plan = slot/"record/create.json"
            need(stat.S_ISDIR((slot/"record").lstat().st_mode) and stat.S_ISREG(plan.lstat().st_mode) and
                 json.loads(plan.read_bytes())["image"]==args.node, "설치 계획의 노드 이미지 불일치")
        return parent, parent.stat().st_dev
    parent, dev = locate()
    with tempfile.TemporaryDirectory(prefix=".sv-record-",dir=parent) as folder:
        config = Path(folder)
        state = config/"state"
        test = state/"journal"
        test.mkdir(parents=True,mode=0o700)
        os.chown(test,1000,1000)
        config.chmod(0o755)
        state.chmod(0o700)
        os.chown(state,1000,1000)
        key = config/"key"
        key.write_bytes(secrets.token_bytes(32))
        key.chmod(0o444)
        need(dev==test.stat().st_dev, "시험 위치가 다른 장치임")
        run_node(args, ["--mount",f"type=bind,src={config},dst=/config,readonly,bind-propagation=rprivate",
                        "--mount",f"type=bind,src={state},dst=/state,bind-propagation=rprivate"])
        entry = test/"identity.json"
        info = entry.lstat()
        need(info.st_mode==stat.S_IFREG|0o600 and info.st_uid==info.st_gid==1000 and
             info.st_nlink==1 and info.st_dev==dev and
             json.loads(entry.read_bytes())==dict(Tenant="trial",Node="trial",Epoch="trial"),
             "시험 기록 내용, 소유자, 권한 또는 장치 불일치")
    need(locate()==(parent,dev), "시험 중 저장 위치 변경")
    return dev


def volume(name, labels=None):
    v, = json.loads(docker("volume","inspect",name))
    need(v["Name"]==name and v["Driver"]=="local" and v["Scope"]=="local" and
         v["Options"] in (None,{}) and v["Mountpoint"]=="/var/lib/docker/volumes/"+name+"/_data"
         and (labels is None or v["Labels"]==labels), "볼륨 위치, 드라이버, 옵션 또는 표식 불일치")


def desktop(args):
    need(args.node!=args.manager,"관리 이미지와 노드 이미지가 같음")
    token = secrets.token_hex(24)
    name = "sv-record-trial-"+token
    names = docker("volume","ls","--format","{{.Name}}").splitlines()
    need(name not in names, "시험 볼륨 이름 겹침")
    if args.check=="prepare":
        need(FIXED not in names, "기존 노드 볼륨 발견")
    else:
        volume(FIXED)
    need(docker("volume","create","--driver","local","--label",LABEL+"="+token,name)==name,
         "시험 볼륨을 만들지 못함")
    def own():
        volume(name,{LABEL:token})
    mount = "type=volume,src="+name+",volume-nocopy"
    try:
        own()
        dev = docker(*COMMON,"--user=0:0","--cap-add=CHOWN","--mount",mount+",dst=/v",
                     "--entrypoint","/usr/local/bin/python",args.manager,"-I","-B","-c",INIT)
        own()
        run_node(args,["--mount",mount+",dst=/config,volume-subpath=config,readonly",
                       "--mount",mount+",dst=/state,volume-subpath=config/state"])
        own()
        check = docker(*COMMON,"--user=1000:1000","--mount",mount+",dst=/v,readonly",
                       "--entrypoint","/usr/local/bin/python",args.manager,"-I","-B","-c",VERIFY)
        need(dev.isdecimal() and dev==check,"시험 볼륨 장치 불일치")
        if args.check!="prepare":
            volume(FIXED)
        return int(dev)
    finally:
        own()
        need(docker("volume","rm",name)==name,"시험 볼륨 정리 실패")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--slot",required=True,choices=["node"+str(i) for i in range(1,6)])
    p.add_argument("--node",required=True)
    p.add_argument("--manager",default="")
    p.add_argument("--check",required=True)
    args = p.parse_args()
    need(args.check=="prepare" or re.fullmatch("[a-f0-9]{64}",args.check),"준비일 대조값 확인 필요")
    env = environment(args)
    if args.slot=="node5":
        print("PC5 실제 볼륨 장치 번호 미확인. 별도 시험 볼륨 사용.")
        dev = desktop(args)
    else:
        dev = linux(args)
    need(environment(args)==env,"확인 중 엔진이나 이미지 변경")
    digest = hashlib.sha256(json.dumps([env,args.slot,args.node,args.manager,dev]).encode()).hexdigest()
    if args.check=="prepare":
        print("RECORD_PREPARED",args.slot,digest)
    else:
        need(args.check==digest,"준비일과 엔진, 이미지, 장치 또는 설정 불일치")
        print("RECORD_READY",args.slot)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if type(exc) is ValueError and not str(exc).isascii() else "입력, 권한, 장치, 파일시스템 또는 정리 실패"
        print("중단. 노드 기록을 확인하지 못했습니다.",reason,"창설과 기동을 진행하지 마세요.",file=sys.stderr)
        sys.exit(2)
