"""A1 substitute for the isolated S12 run only. Never manufacture CA or scope files."""
from pathlib import Path
import job_channels,relay_prepare as r
from s5_s8 import cmd,pin
from s9_s13 import INSTALL,PY
HERE=Path(__file__).parent

def provision(c,later,give):
    job_channels.hosted()
    trial=c['private']/'s3'
    chain=pin(c['public']/'chain.pem')
    later.checkfile('pc2',trial/'chain.pem',chain)
    c['chain_sha']=chain
    renewal='sudoers-sv-relay-renewal'
    rule=HERE/'sv-access'/renewal
    assert pin(rule)=='4785087fcb5822f14c819b936764a57774a03ca9057d9c8c72b8e6ce43617059'
    for pc in ('pc1','pc2','pc3','pc4'):
        assert r.run(c,pc,'cat /etc/saintvision/sv-approval/slot')=='node'+pc[-1]
        folder=Path('/etc/saintvision/sv-approval/issuance')
        r.run(c,pc,cmd('mkdir','-m700',folder))
        for name in ('bootstrap.pub','bootstrap.spki-sha256'):
            src=c['public']/name
            if pc=='pc3':later.call(pc,cmd(PY,'-I','-B','-c',INSTALL,src,folder/name,pin(src)))
            else:give(pc,src,folder/name)
            later.checkfile(pc,folder/name,pin(src))
        if pc=='pc3':
            later.call(pc,'test ! -e /usr/local/sbin/sv-round && '+cmd('install','-m755',HERE/'sv-access/sv-round','/usr/local/sbin/sv-round'))
        later.checkfile(pc,'/usr/local/sbin/sv-round',r.ROUND)
        r.put(c,pc,Path('/root')/renewal,rule.read_text())
        dest=Path('/usr/local/share/sv-access')/renewal
        later.call(pc,'test ! -e '+str(dest)+' && visudo -cf /root/'+renewal+' && '+cmd('install','-D','-m440',Path('/root')/renewal,dest))
        later.checkfile(pc,dest,pin(rule))
    for name in ('bootstrap.pub','bootstrap.spki-sha256'):
        give('pc5',c['public']/name,later.five/'issuance'/name)
    key=trial/'key'
    assert key.read_bytes().startswith(b'-----BEGIN ENCRYPTED '+b'PRIVATE KEY-----') and key.stat().st_nlink==1
    give('pc5',key,later.five/'bootstrap/encrypted.key')
    key.unlink()
    give('pc5',HERE/'relay/sv_round.py',r.TOOL)
    c['middle']['round']=r.TOOL
    c['db_log']('CHECK_TRIAL_A1_SEAL_INPUTS')

def seal(c,later):
    job_channels.hosted()
    assert c['receipt_pin']==pin(c['receipt'])
    later.renewal_ca()
    c['db_log']('CHECK_270B_B_A')
    later.seal_round()
    for pc in ('pc1','pc2','pc3','pc4'):
        later.checkfile(pc,'/etc/saintvision/sv-approval/ca.pem',c['chain_sha'])
        later.checkfile(pc,'/etc/sudoers.d/sv-relay','4785087fcb5822f14c819b936764a57774a03ca9057d9c8c72b8e6ce43617059')
    c['db_log']('CHECK_S12_SEALED_FOUR')
