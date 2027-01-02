"""Only synthetic roles on a disposable hosted runner. No product builds."""
import hashlib,json,os,re,shutil,subprocess,sys,zipfile
from pathlib import Path
import receive_images as r
def need(ok):
    if not ok:raise ValueError("trial condition")
def read(name):return (kit/name).read_text("utf8")
def tagid(name):return r.inspect(name)["Id"]
def execute(pc,ok):
    src=kit/(pc.lower()+".json")
    shutil.copyfile(src,root/"approval.json")
    values=dict(PC=pc,SHA=rev,TREE=tree,PIN=r.filehash(src))
    if pc=="PC3":
        body=re.sub(r"([A-Z]+)='<[^'\n]+>'",lambda x:x[1]+"="+values[x[1]],read("NB-255.bash"))
        args=["bash","-c",read("T0.bash")+"\n"+body]
    else:args=["python3","-IB",str(root/"receive_images.py"),pc,str(root),values["PIN"],rev,tree]
    p=subprocess.run(args,capture_output=True,text=True,timeout=1600)
    lines=p.stdout.splitlines()
    if not ok:
        need(p.returncode==2 and "IMAGE_STOP ValueError manager tag conflict" in p.stderr.splitlines())
        return
    if p.returncode:print("RECEIVE_RC",pc,p.returncode,flush=True)
    need(p.returncode==0 and lines.count("IMAGES_READY "+pc+" "+rev+" "+values["PIN"])==1)
    for role in (("node","manager") if pc=="PC5" else ("node","backend")):
        entry=json.loads(src.read_bytes())[role]
        actual=tagid(entry["tag"])
        need(actual==entry[field] and lines.count("APPROVED_IMAGE "+role+" "+actual)==1)
        print("LOADED",pc,role,actual,flush=True)
    if pc=="PC3":
        need(all(tagid("trial-"+n+":latest")==actual for n in r.ROLES))
        need(lines.count("종료 코드 0")==1)
kit=Path(__file__).resolve().parent
need(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.geteuid()==0)
os.umask(0o077)
root=Path("/root/sv-images")
root.mkdir()
shutil.copyfile(kit/"receive_images.py",root/"receive_images.py")
field={"classic":"imageId","containerd":"manifest"}[sys.argv[1]]
doc=json.loads(read("pc5.json"))
rev,tree=doc["revision"],doc["tree"]
r.local_engine()
need(r.manager_id()==doc["manager"][field])
for name,pin,role in (
 ("node-image.tar","a12be66b7c2938fc02aaac5ad3321a974b3660a9f6152208d85bfbab96ec4f92","node"),
 ("backend.tar","4575b500ca91beeff0db390853ff91883e86c775772a16901383d41380deb16f","backend"),
 ("pc5-manager.tar","dc1212218da31c267c91e91b73eb23b5705c227432bbc0471f85936d37821214","manager")):
    z=Path(sys.argv[2])/(role+".zip")
    need(r.filehash(z)==pin)
    with zipfile.ZipFile(z) as archive:
        need(archive.namelist().count(name)==1)
        with archive.open(name) as src,(root/name).open("xb") as dest:shutil.copyfileobj(src,dest)
    need(r.filehash(root/name)==json.loads(read("pc3.json") if role=="backend" else read("pc5.json"))[role]["archive"])
    print("PIN_OK",role,flush=True)
execute("PC3",True)
old="sv-pc5-manager:local"
need(old not in r.tags() and doc["manager"]["tag"] not in r.tags())
node=tagid(doc["node"]["tag"])
r.docker("image","tag",node,old)
execute("PC5",False)
need(tagid(old)==node and doc["manager"]["tag"] not in r.tags())
r.docker("image","rm",old)
execute("PC5",True)
execute("PC5",True)
print("THREE_APPROVED_IMAGES_OK",sys.argv[1])
