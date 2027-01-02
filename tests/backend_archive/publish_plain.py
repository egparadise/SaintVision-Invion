"""Create a fresh release directory after a clean second engine and provenance audit."""
from pathlib import Path
from export_backend import inspect_bytes,scan,record
from receive_images import need,parse,filehash,archive
import os,re,json,shutil,tempfile
REV="6d33bc7117cb51c2d1932ff6a769c3e3c17df3dc"
TREE="009f4974ef76ba8ac28c3ed189757f84b946034f"
NAMES=("backend.tar","evidence.json","verified.json","packages.json","audit.json","distributions.json","public-blobs.json")
def check(root,run,kind):
    need(kind in ("rehearsal","official"),"kind")
    need({i.name for i in root.iterdir()}==set(NAMES),"unexpected bundle")
    from installation import environment
    files={}
    for name in NAMES:
        p=root/name
        need(p.is_file() and not p.is_symlink() and p.stat().st_nlink==1 and p.stat().st_size>0,"file")
        files[name]=filehash(p)
        if name!="backend.tar":
            scan(p.read_bytes())
            need(not environment(p.read_bytes()),"metadata environment")
            need(not set(inspect_bytes(p.read_bytes())),"private metadata")
    e,v,p,a,d,blobs=[parse((root/n).read_bytes()) for n in NAMES[1:]]
    for item in (e,v):
        need(item["kind"]==kind and item["run"]==run and item["attempt"]==1 and item["revision"]==REV and item["tree"]==TREE,"identity")
    need(v["publishable"] is (kind=="official") and v["workflow"]==os.environ["GITHUB_SHA"],"verified")
    need(v["audit"]==files["audit.json"] and v["packages"]==files["packages.json"] and v["evidence"]==files["evidence.json"],"verification binding")
    need(files["backend.tar"]==d["archive"]==p["archive"]==e["archive"]==a["archive"]==v["archive"],"archive binding")
    need(d["imageId"]==e["imageId"] and d["engineId"]==e["dockerImageId"] and v["image"] in (e["imageId"],e["manifest"]),"image binding")
    need(all(e[k]==value for k,value in archive(root/"backend.tar","localhost/saintvision-backend:"+REV,REV).items()),"changed image")
    need(a["distributions"]==files["distributions.json"] and a["publicBlobs"]==files["public-blobs.json"] and len(blobs)==72,"source proofs")
    need(a["allowlist"]==filehash(Path(__file__).with_name("allow.json")) and not a["findings"] and not a["unresolved"],"review")
    need(a["layers"]>len(d["diffIds"])==4 and a["members"]>0 and e["base"]==d["base"],"base")
    for name in ("var/lib/dpkg/status","var/lib/dpkg/status-old"):
        need(len(d["files"][name]["verifiedFields"])==109,"status evidence")
    from installation import binding
    binding(d,e,files["backend.tar"])
    rows=d["installation"]["entries"]
    need(len(rows)==sum(d["installation"]["totals"].values()) and all(r["buildEnvironment"] is False for r in rows)
        and {r["stage"] for r in rows}=={"pip","apt-dpkg"},"install coverage")
    return dict(revision=REV,tree=TREE,run=run,attempt=1,workflow=v["workflow"],files=files,imageId=e["imageId"],manifest=e["manifest"],engine=e["dockerImageId"])
if __name__=="__main__":
    env=os.environ
    need(env["GITHUB_RUN_NUMBER"]==env["GITHUB_RUN_ATTEMPT"]=="1" and env["GITHUB_REF"]=="refs/heads/ci/codex/backend-once","attempt")
    root=Path(env["RUNNER_TEMP"])/"package"
    authority=check(root,env["GITHUB_RUN_ID"],"official")
    dest=root.parent/"delivery"
    need(not os.path.lexists(dest),"existing output")
    root.rename(dest)
    print("BACKEND_RELEASE_RECORD",json.dumps(authority,sort_keys=True,separators=(",",":")),flush=True)
