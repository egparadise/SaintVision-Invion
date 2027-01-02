"""Host-only isolation of the other synthetic machines for the two legacy inventory checks."""
from contextlib import contextmanager
import json,time
from job_channels import hosted
from continuity import require

def install(c,m,reconnect):
    ids=dict(m.ids)
    require(set(ids)=={"pc1","pc2","pc4","pc5","ubuntu24"} and len(set(ids.values()))==5,"roles")
    def snapshot():
        result={}
        for role,ident in ids.items():
            meta,=inspect(ident)
            require(meta["Id"]==ident and meta["Name"]=="/"+role and meta["State"]["Running"],"role identity")
            result[role]=(meta["Image"],sorted((v["Source"],v["Destination"]) for v in meta["Mounts"]),
                          sorted((k,v["IPAddress"]) for k,v in meta["NetworkSettings"]["Networks"].items()))
        return result
    from prepare_fixture import docker
    def inspect(ident):return json.loads(docker("inspect",ident))
    @contextmanager
    def around(ctx,step):
        hosted()
        require(ctx is c and step in ("look","stop","node") and ids==m.ids,"legacy inventory phase")
        original=snapshot()
        require(not set(ids.values()).intersection(c["old_args"]["SCREENS"].split()+[c["old_args"][k] for k in ("DB","LOGIN","API","OBSERVER")]),"overlap")
        try:
            docker("stop","-t","30",*ids.values())
            require(not set(ids.values()).intersection(docker("ps","-q","--no-trunc").split()),"role still on")
            yield
        finally:
            for ident in ids.values():docker("start",ident)
            require(snapshot()==original,"role mounts or network changed")
            reconnect()
            for pc in ("pc1","pc2","pc4","pc5"):
                for _ in range(60):
                    if m.sh(pc,"if docker info >/dev/null 2>&1; then echo ready; fi")=="ready":break
                    time.sleep(1)
                else:raise RuntimeError("role engine unavailable")
            for pc in ("pc1","pc2","pc4"):
                m.sh(pc,"mkdir -p /run/sshd; if ! pgrep -x sshd >/dev/null; then /usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=no; fi")
    c["around_old_stack"]=around
