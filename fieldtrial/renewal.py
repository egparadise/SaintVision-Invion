import sys,os,re,tarfile,subprocess as sp,shlex
from pathlib import Path
assert os.environ["GITHUB_REF"]=="refs/heads/ci/codex/field-blocks-0091"
p=Path.home()/"field"
normal=p/"normal"
sp.run([sys.executable,"tools/package_normal_renewal.py","--repository",p/"checkout","--output",p/"normal.tar"],check=True)
with tarfile.open(p/"normal.tar") as f:f.extractall(normal,filter="data")
node="nod_"+"8"*26
moved=p/"moved"
proof=moved/"nodes"/node/"rotation.json"
proof.parent.mkdir(parents=True)
proof.write_text("{}")
root=p/"worker"
root.mkdir()
state=p/"state"
state.mkdir()
os.environ.update(PY=sys.executable,PYTHON_BIN=sys.executable,ROOT=str(root),NORMAL=str(normal),PRIVATE=str(p),BUNDLE=str(moved),THIS_NODE=node,STATE=str(state))
os.environ.pop("PYTHONPATH",None)
d=Path("fieldtrial")
for name,args in [("139",["<missing>",moved,proof]),("140",[proof]),("141",[p/"commits"]),("143",[moved]),("144",[proof]*5)]:
    server=name in ("140","141","144")
    os.environ["REPO"]=str(Path.cwd())
    it=iter(([normal,state,moved] if server else [])+args)
    raw=(d/(name+".sh")).read_text()
    if server:raw=(d/"T2P.sh").read_text()+"\n"+raw
    cmd=(d/"T0.sh").read_text()+"\n"+re.sub(r"'<[^'\n]+>'",lambda _:shlex.quote(str(next(it))),raw)
    proc=sp.run(["bash","-c",cmd],capture_output=True,text=True,timeout=20)
    print("renewal",name,proc.returncode,proc.stdout[-250:],proc.stderr[-550:])
    assert proc.returncode and not list(it)
    if server:assert "GUARD_P_OK" in proc.stdout
    assert not any(x in proc.stderr for x in ["invalid choice","unrecognized arguments","usage:","ModuleNotFoundError","ImportError","can't open file"])
    if name=="139":assert "채우지 않은 값" in proc.stderr
assert not (p/"commits").exists() and not list(root.iterdir())
