import os,sys,subprocess as sp,re,json,tempfile,hashlib,time,shutil
from pathlib import Path
import pexpect
assert os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
assert os.environ['GITHUB_REF']=='refs/heads/ci/codex/c15-terminal-audit'
root=Path.cwd()
sha='c34b6577cce419c1d336641d18ff825305efff36'
assert sp.check_output(['git','rev-parse','HEAD'],text=True).strip()==sha
here=Path(__file__).resolve().parent
blocks=json.loads((here/'commands.json').read_text())
prompt='TRIAL_READY> '
def shell():
    c=pexpect.spawn('/bin/bash',['--norc','--noprofile','-i'],env={**os.environ,'PS1':prompt,'PS2':'','TERM':'xterm','HISTFILE':'/dev/null'},encoding='utf8',dimensions=(45,220),timeout=75)
    c.expect_exact(prompt)
    run(c,176)
    return c
def run(c,n,*args,rc=0,word=None,dsn=None,confirm=None):
    line=blocks[str(n)].replace('{{NEXT_CANDIDATE_SHA}}',sha).replace('/opt/saintvision/venv/bin/python',sys.executable)
    for v in args:
        line=re.sub('<[^<>\\n]+>',lambda m:str(v),line,count=1)
    print('start',n,flush=True)
    c.send('\033[200~'+line.rstrip('\n')+'\033[201~\r')
    if confirm:
        if c.expect([r'번호 ([0-9]{4}): ',prompt]):
            print('terminal stopped before confirmation',n,flush=True)
            raise AssertionError(n)
        c.sendline(confirm+' '+c.match.group(1))
    if dsn:
        c.expect_exact('DSN(화면에 나오지 않음): ')
        c.sendline(dsn)
    c.expect_exact(prompt)
    out=c.before.replace('\r','')
    c.sendline('printf "STATUS=%d PID=%d\\n" "$?" "$$"')
    c.expect_exact(prompt)
    if n==4093 and 'STATUS=0 ' not in c.before:
        for error in re.findall(r'"error": "([a-zA-Z_0-9-]+)"',out):
            if error in ('FileNotFoundError','PermissionError','ValueError','DomainError','ImportError','OperationalError','RuntimeError'): print('terminal issue',error)
    assert f'STATUS={rc} PID={c.pid}' in c.before,(n,rc)
    if word: assert word in out,(n,'marker')
    print('terminal',n,rc,'same PID',flush=True)
    return out
def limits(e,tmp):
    c=shell()
    run(c,245,root,tmp)
    run(c,2776)
    assert len(list(tmp.glob('workspace.*/*.tar')))==3
    def attempt(project,expected,action='--check'):
        return run(c,2750,action,e.tenant,project,5,100,rc=expected,dsn=str(e.owner))
    attempt(e.tenant,2)
    result=attempt(e.project,1)
    code=re.search(r'"confirm": "([a-f0-9]{16})"',result)[1]
    attempt(e.project,0,"--apply' '--confirm' '"+code+"' '--reason' 'synthetic terminal trial")
    attempt(e.project,0)
def database():
    from pg_full_schema import upgrade
    import psycopg
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        p=Path(tmp)
        os.umask(0o077)
        (p/'identity').mkdir()
        (p/'README.md').write_text(blocks['inner'])
        (p/'precheck.py').write_bytes((here/'precheck.py').read_bytes())
        (p/'service').write_text('[trial]\nhost=127.0.0.1\nport=54961\nuser=postgres\ndbname=saintvision\n')
        (p/'pass').touch()
        dsn='postgresql://postgres@127.0.0.1:54961/saintvision'
        upgrade(dsn,'0074_device_withdrawal')
        with psycopg.connect(dsn,autocommit=True) as db:
            db.execute('CREATE ROLE trial_operator LOGIN NOINHERIT')
            db.execute('GRANT CREATE ON DATABASE saintvision TO trial_operator')
        first,second=shell(),shell()
        run(first,245,root,p)
        run(first,267,word='GUARD_P_OK')
        for c,slot in [(first,'first'),(second,'second')]:
            run(c,397,p,slot,p/'identity','terminaltrial','terminaldata',word='READ_OK')
        run(second,409,p,p/'identity',word='APPROVED_FILE_OK')
        run(second,409,p,p/'identity',rc=1)
        for service,rc in [('other',2),('trial',0)]:
            run(first,420,p,'trial',service,p/'service',p/'pass','trial_operator',p/'identity',root,sys.executable,rc=rc,word='MATCH' if not rc else 'UNKNOWN')
        upgrade(dsn)
        cfg=p/'settings'
        cfg.write_text(json.dumps(dict(service='trial',expected='trial',operator='trial_operator',services=str(p/'service'),passwords=str(p/'pass'))))
        def check(n,mode):
            out=p/(mode+str(n))
            out.mkdir()
            group=[mode] if n==680 else []
            run(first,n,*group,here/'precheck_v2.py',Path(os.environ['FIELD_VENV'])/'bin/python','/usr/bin/python3.12',root,cfg,p/'identity/approved',out,word='MATCH checked 0')
        check(680,'0090')
        for action in ('install','sync-reader'):
            sp.run([sys.executable,'tools/install_transition_guards.py',action,'--ledger-owner','trial_operator'],check=True,capture_output=True,env=dict(os.environ,PGSERVICE='trial',PGSERVICEFILE=str(p/'service')))
        for n in (680,1677,2384):
            check(n,'extended')
def gateway(live,cert,container,backup=None):
    c=shell()
    run(c,245,root,live)
    run(c,287,'container:'+container,'127.0.0.1',live)
    run(c,2818,word='portalPresent')
    if backup:
        run(c,2845,backup,'docker exec '+container+' nginx -s reload','docker exec '+container+' nginx -t',word='ROLLED_BACK')
        run(c,2836,cert/'ca.crt',cert/'portal.crt',cert/'cp.crt',word='VERIFIED')
    else:
        portal=live/'portal-gateway.conf'
        assets=live/'portal-assets'
        for x in [portal,assets]: x.rename(live.parent/x.name)
        def reload():
            sp.run(['docker','exec',container,'nginx','-s','reload'],check=True)
            time.sleep(1)
        reload()
        run(c,2827,cert/'ca.crt',cert/'cp.crt',word='VERIFIED')
        for x in [portal,assets]: (live.parent/x.name).rename(x)
        reload()
        run(c,2827,cert/'ca.crt',cert/'cp.crt',rc=1,word='REJECTED')
        run(c,2836,cert/'ca.crt',cert/'portal.crt',cert/'cp.crt',word='VERIFIED')
    c.close(force=True)
if __name__=='__main__':
    database()
