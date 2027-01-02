"""NB-240a and NB-191b at the first new DB only. Never run the draft as a field block."""
from continuity import require
import hashlib,json,re,shlex
from pathlib import Path

def credentials():
    return dict(service="sv_backup",service_file=Path("/root/sv-backup-db/service.conf"),
                pass_file=Path("/root/sv-backup-db/pass"))

def bind_backup(c):
    approved=credentials()
    require(c.get("backup_credentials")==approved,"backup setup missing")
    for mapping in (c,c["middle"]):
        require(all(mapping.get(k,v)==v for k,v in approved.items()),"wrong backup connection")
    c["middle"].update(approved)

def attach(ctx,blocks,pins):
    selected={}
    for key in ("T0","240a","191b"):
        raw=blocks[key]
        require(hashlib.sha256(raw.encode()).hexdigest()==pins[key],"backup source changed")
        selected[key]=raw
    source=None
    def execute(c,first):
        nonlocal source
        require(c is ctx,"different backup context")
        folder=c["env_file"].parent
        path=folder/"data-services.json"
        digest=c["data_services_pin"]
        identity=(path,digest,c["db_container"],c["db_volume"])
        if first:
            require(source is None and "backup_credentials" not in c,"duplicate snapshot")
        else:
            require(source==identity and c.get("backup_credentials")==credentials() and
                    all(c.get(k)==v for k,v in credentials().items()),"unapproved backup connection")
        def bound():
            require(path.is_absolute() and path.resolve()==path and path.is_file() and path.stat().st_nlink==1,"data services path")
            raw=path.read_bytes()
            require(hashlib.sha256(raw).hexdigest()==digest,"data services changed")
            pg=json.loads(raw)["postgres"]
            require((pg["container"],pg["volume"])==(c["db_container"],c["db_volume"]),"DB replacement requires review")
        def call(body,marker):
            bound()
            rc,text=c["paste"]("pc3",selected["T0"]+"\n"+body,())
            require(rc==0 and text.splitlines().count(marker)==1 and "중단:" not in text,"backup check failed")
            bound()
        values=dict(OUT=str(folder),PIN=digest,STEP="create" if first else "check")
        body=re.sub(r"(?m)^([A-Z]+)='<[^'\n]+>'$",lambda m:m[1]+"="+shlex.quote(values.pop(m[1])),selected["240a"])
        require(not values and "'<" not in body,"240a inputs")
        call(body,"BACKUP_FILES_READY")
        if first:
            call(selected["191b"],"BACKUP_SNAPSHOT_OK_0074")
            source=identity
            # NB-229 retains its own service and pass paths in targets. Never overwrite those files.
            c.update(credentials(),backup_credentials=credentials())
        return True
    ctx.update(snapshot_after_233=lambda c:execute(c,True),backup_check=lambda c:execute(c,False))
