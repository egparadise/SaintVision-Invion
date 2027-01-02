"""S4 through S13. Read-only comparison with the transfer in the same process."""
from continuity import require
import hashlib,json,re

def observe(ctx):
    import psycopg
    with psycopg.connect(ctx["installer"]().strip().replace("postgresql+psycopg://","postgresql://"),connect_timeout=8) as c:
        c.read_only=True
        for setting in ("transaction isolation level repeatable read","local timezone='UTC'","local datestyle='ISO, YMD'","local extra_float_digits=3","local intervalstyle=postgres","local bytea_output=hex","local statement_timeout='10s'"):
            c.execute("set "+setting)
        db,=c.execute("select system_identifier::text,current_database(),oid::text from pg_control_system(),pg_database where datname=current_database()").fetchall()
        control,=c.execute("select tenant_id::text,kill_switch,version from inv.tenant_controls").fetchall()
        starts,=c.execute("""select tenant_id::text,encode(sha256(convert_to(row_to_json(x)::text,'UTF8')),'hex')
                               from only inv.workspace_starts x""").fetchall()
        rows=c.execute("""select tenant_id::text,workspace_id::text,encode(sha256(convert_to(row_to_json(w)::text,'UTF8')),'hex')
                             from only public.workspaces w order by 3""").fetchall()
        require(starts[0]==ctx["tenant"] and all(t==ctx["tenant"] for t,_,_ in rows),"workspace tenant")
        return (db,control,hashlib.sha256(starts[1].encode("ascii")).hexdigest(),
                tuple(sorted(w for _,w,_ in rows)),hashlib.sha256("".join(h for _,_,h in rows).encode("ascii")).hexdigest())

class WorkspaceGate:
    def __init__(self,ctx,expected,read=observe):
        self.ctx,self.read=ctx,read
        self.db=expected[:3]
        self.tenant=ctx["tenant"]
        self.ids=tuple(sorted(ctx["workspace_ids"]))
        self.start=ctx["workspace_start_pin"]
        self.rows=ctx["workspaces_pin"]
        require(len(set(self.ids))==len(self.ids)==3 and all(self.ids) and all(re.fullmatch("[a-f0-9]{64}",x) for x in (self.start,self.rows)),"workspace inputs")
        self.version=self.check(None)
        self.made=False
    def check(self,version):
        db,control,start,ids,rows=self.read(self.ctx)
        require(db==self.db and ids==self.ids and start==self.start and rows==self.rows,"workspace records changed")
        require(control[:2]==(self.tenant,True) and control[1] is True and type(control[2]) is int and (version is None or control[2]==version),"assignment state changed")
        return control[2]
