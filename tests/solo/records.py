"""S12 device checks. PC5 is a Linux surrogate on its own Docker engine."""
from pathlib import Path
import re,subprocess as sp
from db_stages import pin
from s5_s8 import HEX,PY,cmd,one
from s9_s13 import SLOTS
from job_channels import hosted

PROBE=Path('/opt/saintvision/repo/fieldtrial/node_record_trial.py')
DIGEST='1781b51dbe73c7b412c4586a3bc8997a62498366ad6bf6fce6fe1e11fe389f01'

def load_manager(c):
    hosted()
    m=c['machines']
    archive=Path('/root/approved-images/pc5-manager.tar')
    from frontier import IMAGES,BASE
    info=IMAGES['manager']
    assert IMAGES['sha']==BASE and pin(archive)==info['archive']
    with archive.open('rb') as handle:
        sp.run(['docker','exec','-i',m.ids['pc5'],'docker','load','-q'],stdin=handle,capture_output=True,timeout=200,check=True)
    manager=m.on('pc5','docker','image','inspect','-f','{{.Id}}',info['tag'])
    assert re.fullmatch('sha256:'+HEX,manager)
    assert manager in (info['imageId'],info['manifest'])
    return manager

def prepare(c,later):
    hosted()
    m=c['machines']
    manager=load_manager(c)
    assert pin(PROBE)==DIGEST
    records={}
    probes={}
    for slot in SLOTS:
        pc='pc'+slot[-1]
        if pc!='pc3':
            m.on(pc,'test','!','-e',PROBE)
            m.give(pc,PROBE,PROBE)
        later.checkfile(pc,PROBE,DIGEST)
        image=c['actual_images'][pc]['node']
        if pc=='pc5':
            out=later.call(pc,cmd(PY,'-I','-B',PROBE,'--slot',slot,'--node',image,'--manager',manager,'--check','prepare'))
        else:
            out=later.nb('215a',pc,'RECORD_PREPARED',SLOT=slot,PY=PY,PROBE=PROBE,IMAGE=image,CHECK='prepare')
        records[slot]=one('^RECORD_PREPARED '+slot+' ('+HEX+')$',out)
        probes[pc]=PROBE
        c['db_log']('CHECK_RECORD_PREPARED',pc)
    later.l.update(manager=manager,record=records,probe=probes)

def tables(c,later):
    """Run the accepted table writer on the real pins. A1 access is outside this creation slice."""
    import json
    from db_stages import docker
    import relay_prepare as r
    hosted()
    m=c['machines']
    script=r.platform_ps(r.fetch(Path(__file__).parent/'relay/Test-NewLogin.ps1',r.LOGIN))
    assert script.count('function Get-Table(')==1
    source=script[script.index('function Get-Table('):]
    ps=Path('/opt/microsoft/powershell/7')
    assert ps.resolve(strict=True)==ps and (ps/'pwsh').is_file()
    docker('cp',ps,m.ids['pc5']+':/opt/microsoft/powershell/7')
    m.sh('pc5',"""
set -euC
umask 077
mkdir -m700 /root/SvSsh
for key in relay issue; do ssh-keygen -q -t ed25519 -N '' -C disposable -f /root/SvSsh/$key; done
""")
    rows={}
    addresses=[]
    for slot in SLOTS[:-1]:
        pc='pc'+slot[-1]
        host='198.51.100.1' if pc=='pc3' else '198.51.100.1'+slot[-1]
        public=later.call(pc,"cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub").strip()
        assert re.fullmatch('ssh-ed25519 [A-Za-z0-9+/]{68}',public)
        r.put(c,'pc5',r.ROOT/(slot+'.known'),slot+' '+public+'\n')
        addresses.append(host+' '+public)
        rows[slot]=dict(host=host,owner=False)
    r.put(c,'pc5',r.ROOT/'trial-known','\n'.join(addresses)+'\n')
    r.put(c,'pc5',r.ROOT/'trial-addresses',json.dumps(rows))
    prefix="""$ErrorActionPreference = 'Stop'
$trust = '/root/SaintVisionIssuance'
$keys = '/root/SvSsh'
$known = "$trust/trial-known"
$hosts = Get-Content -Raw "$trust/trial-addresses" | ConvertFrom-Json -AsHashtable
"""
    r.put(c,'pc5',r.ROOT/'trial-tables.ps1',prefix+source)
    later.call('pc5',cmd(ps/'pwsh','-NonInteractive','-NoProfile','-File',r.ROOT/'trial-tables.ps1'),'CONNECTION TABLES READY')
    path=r.ROOT/'hosts.json'
    actual=json.loads(later.call('pc5',cmd('cat',path)))
    assert actual=={s:dict(alias=s,host=row['host'],user='sv-relay',port=22,identity='/root/SvSsh/relay',
                             knownHosts=str(r.ROOT/(s+'.known'))) for s,row in rows.items()}
    operator=r.ROOT/'writer-operator/operator.pub'
    later.checkfile('pc5',operator,pin(c['trust']/'operator.pub'))
    spki=(c['trust']/'operator.spki-sha256').read_text().strip()
    assert re.fullmatch(HEX,spki)
    later.l.update(hosts=path,operator_public=operator,operator_pin=spki)
    c['db_log']('CHECK_GET_TABLE_ONLY_NO_A1')
