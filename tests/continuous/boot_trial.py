"""Execute the approved PC5 prompts on the isolated Linux PC5 engine."""
import base64,re,shlex
from pathlib import Path
from s9_s13 import PC5, PY, SLOTS, need, pin, public_line, one, HEX
import time
PS='/opt/microsoft/powershell/7/pwsh'
SIGN='8a4e33962ebdf5bde7bff60dc683cbcfd13e57bff0e2927635fb7fefd7a7d2e6'
def only(raw,key,value):
    need(raw.count(key)==1,'PC5 interface changed')
    return raw.replace(key,value)
def quote(val):
    val=str(val)
    need(val and not re.search(r"[\r\n\x00'<>]",val),'invalid PC5 input')
    return "'"+val+"'"
def render(raw,fields):
    pending=dict(fields)
    def replace(m):return '$'+m[1]+' = '+quote(pending.pop(m[1]))
    raw=re.sub(r"(?m)^\$(\w+) = '<[^'\n]+>'$",replace,raw)
    need(not pending and "'<" not in raw,'unfilled PC5 block')
    raw=only(raw,r"Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'","'/usr/bin/docker'")
    raw=only(raw,'--host=npipe:////./pipe/dockerDesktopLinuxEngine','--host=unix:///var/run/docker.sock')
    if 'tool' in fields:
        # Keep the reviewed boot_sign.py bytes. Use the same Linux ownership adapter as S11.
        code=base64.b64encode(PC5.encode()).decode()
        raw=only(raw,'& $python -I -B $tool ',f"""& $python -I -B -c 'import base64;exec(base64.b64decode("{code}"))' external $tool """)
    return raw

def run5(x,n,fields,marker,steps=()):
    script=render(x.b[n,1],fields)
    data=base64.b64encode(script.encode('utf-16le')).decode()
    body='cd '+shlex.quote(str(x.repo5))+' || exit 1\numask 077\np=\n'
    body+=''.join('p+='+data[i:i+1800]+'\n' for i in range(0,len(data),1800))
    x.c['db_log']('CHECK_PC5_BOOT_CALL',n,fields.get('step',fields.get('slot')))
    output=x.talk('pc5',body+PS+' -NoProfile -NoLogo -EncodedCommand "$p"',steps,marker)
    need(output.splitlines().count(marker)==1,'PC5 result')
    return output

def prepare(c,x):
    src=Path(__file__).with_name('boot_sign.py')
    dest=Path('/root/boot_sign.py')
    assert pin(src)==SIGN
    c['machines'].give('pc5',src,dest)
    x.checkfile('pc5',dest,SIGN)
    t4={}
    for slot in SLOTS[:-1]:
        pc='pc'+slot[-1]
        tools=x.f['repos'][pc]/'tools'
        t4[pc]=dict(THIS_NODE=x.doc['members'][slot]['id'],PY=PY,LAN=tools,
                    ROOT='/srv/saintvision-node/'+slot+'/worker',NORMAL='/opt/saintvision/normal',PRIVATE=x.f['dirs'][pc])
        x.checkfile(pc,tools/'node_host_boot.py',pin(c['repo']/'tools/node_host_boot.py'))
    x.l.update(boot_method='relay',relay_trial=True,boot_round=x.f['round'],relay_gate='/usr/local/bin/sv-relay-gate',boot_sign=dest,t4=t4,boot_tool=t4['pc3']['LAN']/'node_host_boot.py')
    c['workspace_gate'].after_kill()
    x.boot()
    c['workspace_gate'].after_kill()
    assert set(c['boot_seconds'])==set(SLOTS[:-1])
    c['db_log']('CHECK_S13_BOOT_FOUR_NODE5_ON')

def register(x):
    c,l=x.c,x.l
    node5=x.doc['members']['node5']['id']
    run5(x,'261',dict(step='look',node=node5,line='none'),'PC5_OTHERS_NONE')
    def engine(step):
        run5(x,'235c',dict(step=step,node=node5,repo=x.repo5,python=PY),
             'PC5_NODE_ON' if step=='start' else 'PC5_NODE_OFF')
    engine('stop')
    times={}
    for slot in SLOTS[:-1]:
        pc='pc'+slot[-1]
        node=x.doc['members'][slot]['id']
        start=time.monotonic()
        out=x.nb('10a',pc,LINEAGE='founding',SLOT='none')
        need(one(r'^노드 (\S+)$',out)==node,'boot node')
        container=one('^컨테이너 ('+HEX+')$',out)
        request,h=public_line(out,'REQUEST',None)
        out=x.nb('10b',REQUEST=request,REQUEST_SHA=h,NODE=node,DSN_FILE=l['runtime'],TOOL=l['boot_tool'])
        grant,g=public_line(out,'GRANT',None)
        engine('check')
        args=dict(python=PY,repo=x.repo5,tool=l['boot_sign'],slot=slot,tenant=c['tenant'],epoch=c['epoch'],
                  node=node,container=container,grant=grant,sha=g)
        text=run5(x,'235a',args,'BOOT_SIGNED '+slot+' '+g,[('맞으면 SIGN '+slot+' 을 적으세요: ','SIGN '+slot),x.operator()])
        signature=one('^BOOT_SIGNATURE ([0-9a-f]{128})$',text)
        need(time.monotonic()-start<300,'boot expired')
        text=x.nb('10c',pc,GRANT=grant,GRANT_SHA=g,SIGNATURE=signature)
        times[slot]=time.monotonic()-start
        need(times[slot]<300 and text.splitlines().count('BOOT_REGISTERED')==1,'boot registration')
    engine('start')
    c['boot_seconds']=times
