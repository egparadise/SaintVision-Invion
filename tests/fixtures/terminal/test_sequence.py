"""Synthetic examples. Run only against a newly created empty disposable database."""
import os,time,json,psycopg
from decide import sequence,prerequisite
from register import check_limits

def refuses(fn,stage):
    try:fn()
    except SystemExit as exc:assert stage in str(exc)
    else:raise AssertionError(stage)

def run():
    for v in [[],["  "],None]:
        refuses(lambda:check_limits({"limitations":v}),"NB-73")
    check_limits({"limitations":["synthetic"]})
    tenant="00000000-0000-0000-0000-000000000001"
    m="a"*64
    bundle={"releaseId":"r","review":{"manifestSha256":m}}
    detail={"release":{"releaseId":"r","manifestSha256":m},"acceptances":[]}
    dsn=os.environ["AC12_SYNTHETIC_DSN"]
    def read():
        with psycopg.connect(dsn) as c:
            return sequence(c,tenant,bundle)
    with psycopg.connect(dsn,autocommit=True) as c:
        assert c.info.dbname=="synthetic_ac12" and c.info.host.startswith("/tmp/")
        c.execute("""create table public.release_manifests(tenant_id uuid,release_id text,manifest_sha256 text);
        create table public.acceptance_records(tenant_id uuid,release_id text,accepted_manifest_sha256 text,acceptance_id text,known_limitations jsonb,decided_at timestamptz,outcome text,acceptance_id_ref text);
        create table public.release_acceptance_withdrawals(tenant_id uuid,release_id text,accepted_manifest_sha256 text,acceptance_id text,withdrawn_at timestamptz)""")
        c.execute("insert into public.release_manifests values(%s,'r',%s)",(tenant,m))
        refuses(read,"NB-75")
        refuses(lambda:prerequisite(detail,"r",m),"NB-75")
        c.execute("""insert into public.acceptance_records values(%s,'r',%s,'a','["example"]',now(),'conditional','AC-12')""",(tenant,"b"*64))
        refuses(read,"NB-75")
        c.execute("update public.acceptance_records set accepted_manifest_sha256=%s",(m,))
        refuses(read,"NB-76")
        c.execute("insert into public.release_acceptance_withdrawals values(%s,'r',%s,'other',now())",(tenant,m))
        refuses(read,"NB-76")
        c.execute("update public.release_acceptance_withdrawals set acceptance_id='a'")
        phrase=read()
        item=dict(acceptanceId="a",acceptanceIdRef="AC-12",outcome="conditional",manifestMatches=True,acceptedManifestSha256=m,knownLimitations=["example"])
        detail["acceptances"]=[item]
        prerequisite(detail,"r",m,phrase)
        for bad in ["",phrase.replace(m,"b"*64),phrase.replace(" a "," x "),phrase.rsplit(" ",1)[0]+" "+str(int(time.time())-350)]:
            refuses(lambda:prerequisite(detail,"r",m,bad),"NB-77")
        for wrong in [dict(knownLimitations=[]),dict(acceptedManifestSha256="b"*64),dict(manifestMatches=False)]:
            detail["acceptances"]=[dict(item,**wrong)]
            refuses(lambda:prerequisite(detail,"r",m,phrase),"NB-75")
    print("PASS synthetic sequence and refusal cases")
if __name__=="__main__":run()
