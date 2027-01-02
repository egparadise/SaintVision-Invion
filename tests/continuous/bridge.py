"""Disposable S0-S4 only. No changes to the approved field texts."""
from pathlib import Path
import re,shlex
from continuity import require
from preparation import render
from s1_s4 import paste,remote,archive_account,transition_prompt

def value(text,key,pattern):
    rows=[row[len(key):] for row in text.splitlines() if row.startswith(key)]
    require(len(rows)==1 and re.fullmatch(pattern,rows[0]),"unexpected "+key)
    return rows[0]

def capacity(c):
    c["phase"]("S0-267a-original")
    fields=dict(CONTAINER=c["old_args"]["DB"],EVERY=7,FLOOR=2,WAL_AT="/srv/trial-wal-local",BASE_AT="/srv/trial-wal-local")
    def measure(body):
        return c["prompt"]("pc3",c["db_blocks"]["T0"]+"\n"+render(body,**fields),())
    rc,text=measure(c["parts"]["267a",1])
    require(rc==4 and "PREP_CAPACITY_UNMEASURED" in text and "종료 코드 4" in text.splitlines(),"fresh statistics")
    value(text,"FAR_NEED=",r"least:[1-9]\d{8,16}")
    require("OLD_DAILY=" not in text,"unmeasured old")
    c["phase"]("S0-267a-SYNTHETIC-DAY")
    raw=c["parts"]["267a",1]
    a=raw.index("SELECT coalesce(")
    b=raw.index("  pg_size_bytes",a)
    require("interval '1 day'" in raw[a:b] and "wal_bytes" in raw[a:b],"old trial range")
    rc,text=measure(raw[:a]+"SELECT 86400, greatest(1,ceil(wal_bytes)::bigint),\n"+raw[b:])
    require(rc==0 and text.splitlines().count("PREP_CAPACITY_OK PC3")==1 and "종료 코드 0" in text.splitlines(),"old day fixture")
    c["old_daily"]=value(text,"OLD_DAILY=",r"[1-9]\d{0,15}")
    far=value(text,"FAR_NEED=",r"full:[1-9]\d{8,16}")
    paste(c,"pc4","267b",dict(FAR_AT="/mnt/trial-wal-far",FAR_NEED=far),"PREP_CAPACITY_OK PC4")
    c["surrogates"].append("NB-267a first refused a fresh DB. The synthetic day uses its actual WAL bytes; no field capacity claim.")

def moved(c):
    c["phase"]("S1-after-229c-213")
    b=c["db_blocks"]
    prefix=b["T0"]+"\n"+render(b["T1"],REPO=c["repo"],APPROVED_SHA=c["product"],PRIVATE=c["private"])+"\n"
    rc,text=c["prompt"]("pc3",prefix+render(c["parts"]["213",1],CONTAINER=c["db_container"]),())
    require(rc==3 and text.splitlines().count("종료 코드 3")==1 and "WAL_STATS_SHORT " in text,"move statistics")
    row=value(text,"통계 시작 ",r".* 쌓인 WAL (0|[1-9]\d{0,4})\.\d\dGiB")
    c["moved"]=row.split()[-1][:-3]
    c["wal_inputs"]=(c["old_daily"],c["moved"])

def setup(c):
    from db_stages import docker
    import ipaddress
    old=c["prepare_inputs"]["transfer"]
    addr=docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',"pc4")
    c["archive_account"]=(addr,Path("/mnt/trial-wal-far/archive"),"runner",c["users"]["pc4"])
    _,top,_,reader=archive_account(c)
    gateway=docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private")
    require(str(ipaddress.IPv4Address(gateway))==gateway,"gateway")
    known=Path(old["KNOWN"])
    require(known==Path("/home")/c["users"]["pc3"]/"known" and not known.is_symlink(),"known")
    hosts=known.read_text()
    require(hosts.startswith(addr+" ssh-ed25519 "),"PC4 host")
    remote(c,"pc3-runner","set -C\ncat >sv-reviewed-known",hosts)
    remote(c,"pc4","mountpoint -q /mnt/trial-wal-far && chmod 755 /mnt/trial-wal-far")
    log=paste(c,"pc3-runner","259a",dict(STEP="make",HOST=addr,KNOWN="/home/runner/sv-reviewed-known"),"ARCHIVE_KEY ")
    pub=value(log,"ARCHIVE_KEY ",r"ssh-ed25519 AAAA[A-Za-z0-9+/]{60,80}={0,2}")
    paste(c,"pc4","259b",dict(STEP="make",TOP=top,FROM=gateway,PUB=pub,READER=reader),"ARCHIVE_ACCOUNT_READY",steps=transition_prompt("sv-archive"))
    paste(c,"pc3-runner","259c",dict(HOST=addr,TOP=top),"ARCHIVE_LINK_OK")
    def key(step,mark):
        return paste(c,"pc3-user","257c",dict(STEP=step,**{k:old[k] for k in ("P4","KNOWN","KEY")}),mark)
    fp=value(key("show","KEY_WORKS "),"KEY_WORKS ",r"SHA256:[A-Za-z0-9+/]{43}")
    # Only the isolated PC4 fixture needs local sudo for NB-257b's cross-account check.
    require(reader=="trialrestore","fixture reader")
    remote(c,"pc4","set -C\nprintf '%s\\n' 'trialrestore ALL=(root) NOPASSWD: /usr/bin/python3 -I -B -c * others SHA256\\:* trialrestore' >/etc/sudoers.d/sv257review\nchmod 440 /etc/sudoers.d/sv257review\nvisudo -c >/dev/null")
    try:
        for step,mark in (("look","KEY_LINE 1 "),("remove","KEY_LINE_REMOVED ")):
            paste(c,"pc4-user","257b",dict(STEP=step,FP=fp),mark)
    finally:
        remote(c,"pc4","rm -- /etc/sudoers.d/sv257review\nvisudo -c >/dev/null")
    key("refused","KEY_REFUSED "+fp)
    key("discard","KEY_FILES_REMOVED")

def outbox(c,src,pin,step):
    user=c["users"]["pc3"]
    name="S4-"+pin[:16]
    folder=Path("/home")/user/"sv-pc4-copy"/name
    result=Path("/root/sv-pc4-copy")/(name+".pc4-restore.json")
    marker="PC4_COPY_READY "+str(folder) if step=="make" else "PC3_COPY_REMOVED"
    text=paste(c,"pc3","257a",dict(STEP=step,STAGE="S4",SRC=src,PIN=pin,OWNER=user),marker)
    require(text.splitlines().count(marker)==1,"copy result")
    if step=="make":return folder
    from db_stages import pin as digest
    require(text.splitlines().count("PC4_RESULT_KEPT "+str(result)+" "+digest(result))==1,"kept")
    return result

def send(c,work,folder):
    from db_stages import pin
    require(work.parent==Path(c["prepare_inputs"]["transfer"]["DEST"]) and re.fullmatch(r"pc4-check\.\w{8}",work.name),"work")
    for name in ("manifest.json","snapshot.dump"):
        c["copy"]("pc3-user",folder/name,"pc4-user",work/"copy"/name,pin(folder/name))
    for name in ("verify.tar","pc4_restore.py"):
        kit=c["restore_tools"]
        file=kit["path"]/name
        require(pin(file)==kit["files"][name],"tool pin")
        c["copy"]("pc3",file,"pc4-user",work/name,pin(file))

def result(c,work,folder,pin):
    from db_stages import pin as digest
    path=folder.with_suffix(".pc4-restore.json")
    c["copy"]("pc4-user",work/"pc4-restore.json","pc3-user",path,pin)
    require(digest(path)==pin,"result pin")
    return path

def record(c,step):
    from db_stages import pin
    out,h=c["install_source"]
    require(h==c["data_services_pin"]==pin(out/"data-services.json") and c["install_step"]=="close","source")
    expected={"record":"RECORD_DB_OPEN runner /run/sv-record-db/pass","record-close":"RECORD_DB_CLOSED"}[step]
    text=paste(c,"pc3","256",dict(STEP=step,WHO="runner",LEDGER="none",OUT=out,PIN=h),expected,t1=True)
    require([s for s in text.splitlines() if s.startswith("RECORD_DB_")]==[expected],"record status")
    if step=="record-close":
        import os
        require(not os.path.lexists("/run/sv-record-db"),"record remains")
