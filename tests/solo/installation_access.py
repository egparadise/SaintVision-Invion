"""Reopen the S4 installation connection only for the duration of one later operation."""
from contextlib import contextmanager
from pathlib import Path
from hashlib import sha256
import re
from continuity import require

TRIAL=("4a4ddeb737e6fe3e617aba7573f936932b5dcad3e5838b330410f941992fd4d6","1981d404d63c36590bffdf1f8954727b143656e44c9a32ab1582f93ec69ca312")
REVIEWED=("4aa15daca02f90bd483e929aa8d399bf38bf698e1c696d0274e3c2f6fa4c14c9","6f9645b3e5ce220d34a7612044fe4dbfffc9116188a808fb92e82e98bbdfd26a")

def contract(c):
    block=c["parts"]["256",1]
    require(c["db_blocks"].get("256",block)==block,"installation override")
    pair=tuple(sha256(raw.encode()).hexdigest() for raw in (c["db_blocks"]["T0"],block))
    require(pair in (TRIAL,REVIEWED),"mixed installation blocks")
    if pair==REVIEWED:
        return {"WHO":"none"}," LOGIN_FILE=/run/sv-install-db/login",("service.conf","pass","login")
    return {},"",("service.conf","pass")

def digest(path):
    require(path.is_file() and not path.is_symlink(),"installation source type")
    return sha256(path.read_bytes()).hexdigest()

@contextmanager
def session(c):
    from s1_s4 import paste
    require(c.get("install_step")=="close" and not c.get("install_close_unverified"),"installation session order")
    out,pin=c["install_source"]
    owner=c["founding_owner"]
    require(re.fullmatch("[a-z][a-z0-9_]{0,62}",owner) and owner!="none","ledger owner")
    require(out.is_absolute() and digest(out/"data-services.json")==pin==c["data_services_pin"],"installation source changed")
    extra,suffix,names=contract(c)
    frozen=dict(c,parts=dict(c["parts"]),db_blocks=dict(c["db_blocks"]))
    def apply(step,marker):
        text=paste(frozen,"pc3","256",dict(STEP=step,OUT=out,PIN=pin,LEDGER=owner if step=="open" else "none",**extra),marker,t1=True)
        lines=text.splitlines()
        require(lines.count(marker)==1 and lines.count("종료 코드 0")==1 and lines.index(marker)<lines.index("종료 코드 0"),"installation result")
    c["install_step"]="opening"
    try:
        apply("open","INSTALL_DB_OPEN PGSERVICE=sv_install SERVICE_FILE=/run/sv-install-db/service.conf PASS_FILE=/run/sv-install-db/pass"+suffix)
        c["install_files"]=tuple(digest(Path("/run/sv-install-db")/name) for name in names)
        c["install_step"]="open"
        yield
        require(c["install_source"]==(out,pin) and c["data_services_pin"]==pin and digest(out/"data-services.json")==pin,"source drift")
    finally:
        c["install_step"]="closing"
        try:apply("close","INSTALL_DB_CLOSED")
        except BaseException:
            c["install_close_unverified"]=True
            raise
        c["install_step"]="close"
