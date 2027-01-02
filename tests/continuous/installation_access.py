"""Reopen the S4 installation connection only for the duration of one later operation."""
from contextlib import contextmanager
from pathlib import Path
from hashlib import sha256
import re
from continuity import require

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
    require(sha256(c["parts"]["256",1].encode()).hexdigest()=="1981d404d63c36590bffdf1f8954727b143656e44c9a32ab1582f93ec69ca312","installation block changed")
    frozen=dict(c,parts=dict(c["parts"]),db_blocks=dict(c["db_blocks"]))
    def apply(step,marker):
        text=paste(frozen,"pc3","256",dict(STEP=step,OUT=out,PIN=pin,LEDGER=owner if step=="open" else "none"),marker,t1=True)
        lines=text.splitlines()
        require(lines.count(marker)==1 and lines.count("종료 코드 0")==1 and lines.index(marker)<lines.index("종료 코드 0"),"installation result")
    c["install_step"]="opening"
    try:
        apply("open","INSTALL_DB_OPEN PGSERVICE=sv_install SERVICE_FILE=/run/sv-install-db/service.conf PASS_FILE=/run/sv-install-db/pass")
        c["install_files"]=tuple(digest(Path("/run/sv-install-db")/name) for name in ("service.conf","pass"))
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
