import os,re,shlex
from pathlib import Path
from continuity import require
from preparation import BASE,render
def paste(c,pc,tag,values,marker,*,t1=False,steps=()):
    b=c["db_blocks"]
    c["phase"]("NB-"+tag+"-"+pc)
    src=b[tag] if tag in b else c["parts"][tag,1]
    prefix=b["T0"]+"\n"
    if t1:prefix+=render(b["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=c["private"])+"\n"
    rc,text=c["prompt"](pc,prefix+render(src,**values),steps)
    text=text.replace("\r","")
    require(rc==0 and marker in text and "종료 코드 0" in text.splitlines() and "event not found" not in text,tag+" failed")
    return text

def restore_tools(c):
    from db_stages import pin
    checkout=c["private"]/"restore-repo"
    from db_stages import cmd
    cmd("git","clone","--no-local","--no-checkout",c["repo"],checkout)
    cmd("git","-C",checkout,"checkout","--detach",BASE)
    require(cmd("git","-C",checkout,"rev-parse","HEAD")==BASE and checkout.resolve()!=c["repo"].resolve(),"separate restore checkout")
    c["restore_repo"]=checkout
    dest=c["private"]/"approved-restore"
    text=paste(c,"pc3","163a",dict(SOURCE=checkout,APPROVED_SHA=BASE,EXPORT=dest),"TOOLS sha256:")
    image,=re.findall(r"(?m)^TOOLS (sha256:[a-f0-9]{64})$",text)
    files={f:pin(dest/f) for f in ("verify.tar","pc4_restore.py","pc4_founding_restore.py")}
    for f,digest in files.items():require(text.splitlines().count(digest+"  "+f)==1,"restore pin")
    c["restore_tools"]=restore_identity(c,dest,files,image)
def restore_identity(c,dest,files,image):
    # Docker containerd exports an index ID. PC4's vfs loader identifies the same
    # immutable image by its config digest. Pin it from the approved export BEFORE transfer.
    import tarfile,json,hashlib
    from db_stages import docker,pin
    info,=json.loads(docker("image","inspect",image))
    require(info["Id"]==image and (info["Os"],info["Architecture"])==("linux","amd64"),"restore image")
    with tarfile.open(dest/"verify.tar","r:") as archive:
        def metadata(name):
            member,=[m for m in archive if m.name==name]
            require(member.isfile() and 0<member.size<4194304,"restore metadata")
            return archive.extractfile(member).read()
        entry,=json.loads(metadata("manifest.json"))
        raw=metadata(entry["Config"])
    config=json.loads(raw)
    layers=info["RootFS"]["Layers"]
    require((config["os"],config["architecture"])==("linux","amd64") and layers
            and config["rootfs"]["diff_ids"]==layers and len(entry["Layers"])==len(layers)
            and pin(dest/"verify.tar")==files["verify.tar"],"restore config and layers")
    local="sha256:"+hashlib.sha256(raw).hexdigest()
    require(remote(c,"pc4","docker info -f '{{.Driver}}'")=="vfs","PC4 restore engine")
    return dict(path=dest,files=files,image=local,source_image=image)

def remote(c,pc,script,data=""):
    rc,out=c["channels"][pc]("set -eu -o pipefail\numask 077\n"+script,data)
    require(rc==0,"S3 "+pc+" operation failed")
    return out.strip()

def founding_outbox(c,source,approved):
    import hashlib
    user=c["users"]["pc3"]
    parent=Path(c["prepare_inputs"]["transfer"]["OUT"])
    require((user,parent)==c["approved_outbox"] and parent.is_absolute(),"NB-191a account or folder changed")
    body=c["parts"]["191c",1]
    require("191c" not in c["db_blocks"] and hashlib.sha256(body.encode()).hexdigest()==
            "0f68371372a6cfb86cf291d909a8baf6cd49771580064d9fe9236dea742aa0b3","NB-191c source")
    kit=c["restore_tools"]
    names=("verify.tar","pc4_restore.py","pc4_founding_restore.py","manifest.json","snapshot.dump")
    require(set(kit["files"])==set(names[:3]) and isinstance(approved,tuple) and len(approved)==2,"S3 approvals")
    pins={**kit["files"],**dict(zip(names[3:],approved))}
    require(all(re.fullmatch("[a-f0-9]{64}",h) for h in pins.values()),"S3 file pins")
    out=parent/("S3-"+os.urandom(8).hex())
    args=dict(ACCOUNT=user,PARENT=parent,KIT=kit["path"],SOURCE=source,OUT=out,MODE="163b",
              TAR_SHA=pins[names[0]],LAUNCHER_SHA=pins[names[1]],FOUNDING_SHA=pins[names[2]],
              MANIFEST_SHA=approved[0],ARCHIVE_SHA=approved[1])
    ready="BACKUP_OUT_READY 163b 5"
    lines=paste(c,"pc3","191c",args,ready).splitlines()
    require(lines.count("종료 코드 0")==1 and lines.index(ready)<lines.index("종료 코드 0"),"S3 completion")
    checks=[line for line in lines if line.startswith(("ORIGINAL ","COPY ","BACKUP_OUT_READY"))]
    require(checks==[kind+" "+pins[n]+" "+n for n in names for kind in ("ORIGINAL","COPY")]+[ready],
            "S3 original and copy receipts")
    return out,pins

def transfer(c,work,stage,source=None,seen=None,*,approved=None):
    from db_stages import cmd,pin
    from cold_login import put
    user=c["users"]["pc3"]
    settings=c["prepare_inputs"]["transfer"]
    require(work.parent==Path(settings["DEST"]) and re.fullmatch(r"pc4-check\.[a-zA-Z0-9]{8}",work.name),"PC4 destination")
    args={k:settings[k] for k in ("P4","KNOWN","KEY")}
    sent=source is not None
    if sent and stage=="S3":
        out,expected=founding_outbox(c,source,approved)
        args.update(OUT=out,MODE="163b")
    elif sent:
        require(stage in ("S1","S8"),"unknown transfer stage")
        out=Path(settings["OUT"])/stage
        cmd("install","-d","-o",user,"-g",user,"-m","0700",out)
        files={n:source/n for n in ("manifest.json","snapshot.dump")}
        kit=c["restore_tools"]
        for n,val in kit["files"].items():
            if n=="pc4_founding_restore.py" and stage!="S3":continue
            files[n]=kit["path"]/n
            require(pin(files[n])==val,"restore kit changed")
        for name,f in files.items():
            cmd("install","-o",user,"-g",user,"-m","0600",f,out/name)
            require(pin(f)==pin(out/name),"outbox changed")
        expected={n:pin(f) for n,f in files.items()}
        args.update(OUT=out,MODE="178")
    else:args.update(STAGE=stage)
    script=c["db_blocks"]["T0"]+"\n"+render(c["parts"]["191",1 if sent else 2],WORK=work,**args)
    rc,text=c["prompt"]("pc3-user",script,())
    require(rc==0 and "종료 코드 0" in text.splitlines(),"PC4 transfer")
    if sent:
        for n,h in expected.items():require(text.splitlines().count(h+"  "+n)==1,"sent bytes")
        return
    folder=Path(re.findall(r"(?m)^/home/"+re.escape(user)+r"/pc4-return\.[a-zA-Z0-9]{8}$",text)[0])
    dest=c["private"]/("returned-"+stage)
    dest.mkdir(mode=0o700)
    for name,key in seen.items():
        f=folder/name
        require(f.resolve(strict=True)==f and f.is_file() and f.stat().st_nlink==1 and f.stat().st_mode&0o777==0o600,"return folder")
        require(key+"  "+name in text.splitlines(),"received hash")
        put(dest/name,f.read_bytes())
        require(pin(dest/name)==key,"PC4 result replaced")
    return dest

def backup_fields(c):
    from snapshot_gate import credentials
    require(c["backup_credentials"]==credentials() and c["backup_check"](c) is True,"backup login")
    return {k.upper():v for k,v in credentials().items()}

def snapshot(c):
    from db_stages import pin
    import json
    src=c["private"]/"s3-snapshot"
    result=paste(c,"pc3","162a",dict(backup_fields(c),TENANT=c["tenant"],EPOCH=c["epoch"],ORIGINAL=src),"manifestSha256",t1=True)
    manifest,archive=(pin(src/x) for x in ("manifest.json","snapshot.dump"))
    require(manifest in result and archive in result,"snapshot hashes")
    out=paste(c,"pc4-user","163b",{},"WORK ")
    work,=re.findall(r"(?m)^WORK (/\S+)$",out)
    work=Path(work)
    transfer(c,work,"S3",src,approved=(manifest,archive))
    tools=c["restore_tools"]
    files=tools["files"]
    args=dict(WORK=work,ORIGINAL=src,TOOLS=tools["image"],POSTGRES=c["pg_ids"]["pc4"],
        DIGEST=c["pg_digest"],TAR_SHA=files["verify.tar"],LAUNCHER_SHA=files["pc4_restore.py"],
        FOUNDING_SHA=files["pc4_founding_restore.py"],PIN=manifest,ARCHIVE=archive)
    answer=paste(c,"pc4-user","164b",args,"PC4_FOUNDING_RESTORE_OK")
    hashes={n:re.findall(r"(?m)^([a-f0-9]{64})  verified/"+re.escape(n)+"$",answer)[0] for n in ("result.json","witness.json")}
    dest=transfer(c,work,"S3",seen=hashes)
    paste(c,"pc3","162b",dict(RESTORE=dest,RESULT_SHA=hashes["result.json"],WITNESS_SHA=hashes["witness.json"]),"RESTORE_FILES_READY ",t1=True)
    tool,db=[re.search(pattern+"[a-f0-9]{32}",answer)[0] for pattern in ("pc4-verify-","sv-independent-restore-")]
    paste(c,"pc4-user","165",dict(WORK=work,TOOL_NAME=tool,DB_NAME=db,PIN=manifest),"PC4_COPY_REMOVED")
    c["founding_restore"]=dest
def freeze74(c):
    import pexpect,json
    from db_stages import pin
    from s5_s8 import RESTORE
    c["phase"]("S4-frozen-backup")
    backup=c["private"]/"frozen74"
    values=backup_fields(c)
    args=iter([values["SERVICE"],values["SERVICE_FILE"],values["PASS_FILE"],"",c["restore_repo"],c["python"],backup])
    body=c["parts"]["54a",1]
    require(body.count("{{C19_PC3_RESTORE_SHA256}}")==1 and pin(c["repo"]/"tools/pc3_restore.py")==RESTORE,"restore tool")
    body,count=re.subn(r"'<[^'\n]+>'",lambda m:shlex.quote(str(next(args))),body.replace("{{C19_PC3_RESTORE_SHA256}}",RESTORE))
    require(count==7,"backup parameters")
    b=c["db_blocks"]
    prefix=b["T0"]+"\n"+render(b["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=c["private"])+"\n"
    rc,out=c["prompt"]("pc3",prefix+body,())
    manifest=backup/"manifest.json"
    digest=pin(manifest)
    require(rc==0 and digest in out and "transferSha256" in out,"frozen manifest")
    tools=c["restore_tools"]
    body=c["parts"]["178",1]
    body,count=re.subn(r"OWNER='<[^'\n]+>'","OWNER=''",body)
    require(count==1,"0074 no ledger owner")
    script=b["T0"]+"\n"+render(body,PROFILE="0074",TOOLS=tools["image"],POSTGRES=c["pg_ids"]["pc4"],
        DIGEST=c["pg_digest"],TAR_SHA=tools["files"]["verify.tar"],LAUNCHER_SHA=tools["files"]["pc4_restore.py"],PIN=digest)
    c["phase"]("S4-frozen-restore")
    with c["spawn"]("pc4-user",script) as child:
        child.expect(r"WORK (/\S+/saintvision-share/pc4-check\.\w{8})\r?\n")
        work=Path(child.match[1])
        child.expect(r"번호 ([0-9]{4}): ")
        reply="COPIED "+child.match[1]
        transfer(c,work,"S1",backup)
        child.sendline(reply)
        child.expect(r"([a-f0-9]{64})  pc4-restore.json\r?\nPC4_RESTORE_OK")
        result=child.match[1]
        child.expect_exact("PC3 화면에 나온 해시를 적으세요: ")
        returned=transfer(c,work,"S1",seen={"pc4-restore.json":result})/"pc4-restore.json"
        require(pin(returned)==result and pin(manifest)==digest and json.loads(returned.read_bytes())["manifestSha256"]==digest,"wrong transfer")
        child.sendline(result)
        child.expect_exact("PC4_COPY_REMOVED")
        child.expect(pexpect.EOF)
        child.close()
        require(child.exitstatus==0,"PC4 cleanup")
    c.update(frozen_manifest=manifest,frozen_pin=digest,pc4_result=returned)
