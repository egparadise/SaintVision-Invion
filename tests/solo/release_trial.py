"""Only on the ephemeral trial fleet. The archive volume is not a physical disk."""
from pathlib import Path
from ipaddress import IPv4Address
import re
from s1_s4 import archive_account,paste,remote,archive_receipt
from s5_s8 import one,HEX,pin
from s9_s13 import install
from db_stages import docker
import job_channels

def prepare(c):
    job_channels.hosted()
    addr=c['machines'].address('pc4')
    gateway=docker('network','inspect','-f','{{(index .IPAM.Config 0).Gateway}}','trial-private')
    assert str(IPv4Address(gateway))==gateway
    c['archive_account']=(addr,Path('/mnt/trial-wal-far/archive'),'runner',c['users']['pc4'])
    _,top,_,reader=archive_account(c)
    known=Path(c['prepare_inputs']['transfer']['KNOWN'])
    assert known==Path('/home')/c['users']['pc3']/'known' and known.resolve()==known
    hosts=known.read_text()
    assert re.fullmatch(re.escape(addr)+r' ssh-ed25519 [A-Za-z0-9+/]{68}\n',hosts)
    remote(c,'pc3-runner','set -C\ncat >sv-reviewed-known',hosts)
    remote(c,'pc4','mountpoint -q /mnt/trial-wal-far && chmod 755 /mnt/trial-wal-far')
    out=paste(c,'pc3-runner','259a',dict(STEP='make',HOST=addr,KNOWN='/home/runner/sv-reviewed-known'),'ARCHIVE_KEY ')
    pub=one(r'^ARCHIVE_KEY (ssh-ed25519 A{4}[A-Za-z0-9+/]{60,80}={0,2})$',out)
    prompt=re.compile(r'(?m)^  대상: sv-archive\r?\n  사유: 기록 보관\r?\n대상 이름과 번호를 한 칸 띄어 적으세요\. 번호 ([1-9][0-9]{3}): ')
    paste(c,'pc4','259b',dict(STEP='make',TOP=top,FROM=gateway,PUB=pub,READER=reader),'ARCHIVE_ACCOUNT_READY',
          steps=[(prompt,lambda m:'sv-archive '+m[1])])
    paste(c,'pc3-runner','259c',dict(HOST=addr,TOP=top),'ARCHIVE_LINK_OK')
    c['wal_account']=c['archive_account']
    c['db_log']('CHECK_TRIAL_ARCHIVE_259ABC')

def finish(c,later):
    job_channels.hosted()
    src=Path(__file__).with_name('release_receipt.py')
    dest=c['private']/src.name
    assert pin(src)=='ca654a986e1b198f9eda344dc1793266e99b62b5e4e76926dadbb1bc84bd8828'
    install(dest,src.read_bytes())
    assert pin(dest)==pin(src) and dest.stat().st_mode&0o7777==0o600
    later.l['nb193']=dest
    later.receipt('S12',c['env_file'])
    assert pin(c['receipt'])==c['receipt_pin']
    c['db_log']('CHECK_193_259D_RECEIPT_BEFORE_SEAL')
