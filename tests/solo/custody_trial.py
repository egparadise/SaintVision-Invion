"""S0 backup inputs on a disposable PC4 only. No private key leaves that role."""
from pathlib import Path
from datetime import datetime,timezone
import re,job_channels,relay_prepare as r
from s5_s8 import HEX,one,cmd
from db_stages import pin
HERE=Path(__file__).parent

def prepare(c,later):
    job_channels.hosted()
    key=Path('/root/trial-custodian/identity')
    store=Path('/srv/trial-keep/founding')
    pub=r.run(c,'pc4',"""
set -C
mkdir -m700 /root/trial-custodian /srv/trial-keep
age-keygen -o /root/trial-custodian/identity 2>/dev/null
age-keygen -y /root/trial-custodian/identity
""")
    assert re.fullmatch('age1[a-z0-9]{58}',pub)
    observed=later.nb('215c','pc4','BACKUP_RECORD_PREPARED',FOLDER=store,CHECK='prepare')
    record=one('^BACKUP_RECORD_PREPARED ('+HEX+')$',observed)
    work=r.ROOT/'backup-work'
    r.run(c,'pc5',cmd('mkdir','-m700',work))
    later.l.update(identity=key,recipient=pub,store=store,record_folder=record,work5=work)
    c['db_log']('CHECK_215C_AND_TRIAL_RECIPIENT')

def collect(c,later):
    job_channels.hosted()
    l=later.l
    assert r.run(c,'pc4',cmd('/usr/bin/age-keygen','-y',l['identity']))==l['recipient']
    times=later.doc['renewal']
    end=min(datetime.fromisoformat(v) for v in [times['controlExpiry'],*times['nodeExpiries'].values()])
    assert end>datetime.now(timezone.utc) and end.tzinfo==timezone.utc
    l['end']=end.strftime('%Y-%m-%dT%H:%M:%SZ')
    later.custody()
    assert re.fullmatch(HEX,c['founding_backup_pin'])
    c['db_log']('CHECK_S12_PINNED_BEFORE_RECEIPT')
