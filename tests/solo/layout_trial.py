"""Disposable S12 linkage. Reuse four_live_setup restricted relay on separate Linux roles."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
import re,hashlib
from cryptography import x509
import job_channels,relay_prepare as r
from db_stages import pin,docker
from s5_s8 import PY,HEX,cmd
from s9_s13 import SLOTS
HERE=Path(__file__).parent
REPO=Path('/opt/saintvision/repo')
FIELD=REPO/'fieldtrial'

def access(c,later):
    job_channels.hosted()
    public=r.run(c,'pc5',"cut -d' ' -f1,2 /root/SvSsh/relay.pub")
    assert re.fullmatch(r'ssh-ed25519 [a-zA-Z0-9+/]{68}',public)
    assert docker('inspect','-f','{{(index .NetworkSettings.Networks "trial-fleet").IPAddress}}',c['machines'].ids['pc5'])=='198.51.100.15'
    operator=c['trust']/'operator.pub'
    spki=later.l['operator_pin']
    assert re.fullmatch(HEX,spki)
    for slot in SLOTS[:-1]:
        pc='pc'+slot[-1]
        control=pc=='pc3'
        for name in ('s12.py','s14.py','renewal_step.py'):
            src=HERE/'fieldtrial'/name
            if not control:c['machines'].give(pc,src,FIELD/name)
            later.checkfile(pc,FIELD/name,pin(src))
        if not control:
            src=Path('/root/received-operator.pub')
            r.put(c,pc,src,operator.read_text())
            later.nb('147a',pc,'PUBLIC_KEY_INSTALLED operator '+spki,ROLE='operator',SRC=src,PIN=spki)
        later.checkfile(pc,operator,pin(operator))
        rule='sudoers-sv-relay'+('-control' if control else '')
        for name in ('sv-relay-gate','sv-founding-backup',rule):
            src=HERE/'sv-access'/name
            r.put(c,pc,Path('/root')/name,src.read_text())
        # As in a4441e7b four_live_setup, restrict the key to this slot and this trial network.
        key='restrict,from="198.51.100.15",command="/usr/local/bin/sv-relay-gate '+slot+'" '+public+'\n'
        r.run(c,pc,f"""
! id sv-relay >/dev/null 2>&1 || exit 1
test ! -e /etc/sudoers.d/sv-relay
test ! -e /usr/local/bin/sv-relay-gate
adduser --quiet --disabled-password --gecos '' sv-relay
install -d -o root -g root -m755 /home/sv-relay /home/sv-relay/.ssh
install -m755 /root/sv-relay-gate /usr/local/bin/sv-relay-gate
test ! -e /usr/local/sbin/sv-founding-backup
install -m755 /root/sv-founding-backup /usr/local/sbin/sv-founding-backup
visudo -cf /root/{rule} >/dev/null
install -m440 /root/{rule} /etc/sudoers.d/sv-relay
install -d -m755 /run/sshd
sshd -t
if ! ss -Hltn 'sport = :22' | grep -q .; then /usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=no; fi
""")
        r.put(c,pc,Path('/home/sv-relay/.ssh/authorized_keys'),key)
        r.run(c,pc,'chmod 644 /home/sv-relay/.ssh/authorized_keys')
        if control:
            for label,p in (("python",Path(PY)),("endpoint",REPO/"tools/node_layout_endpoint.py"),
                            ("policy",REPO/"deploy/lan/peer_policy_phase.py"),("trust",c["trust"]),("state",c["state"])):
                assert p.resolve(strict=True)==p
                for level,entry in enumerate((p,*p.parents)):
                    st=entry.stat()
                    if st.st_uid!=0 or st.st_mode & 0o022:
                        c["db_log"]("DIAG_PC3_OWNER",label,level)
                        raise RuntimeError("PC3 ownership")
            c["db_log"]("CHECK_PC3_151A_PATHS")
        roles=['endpoint','observe','backup']
        if control:roles+=['gate','close']
        for role in roles:
            later.nb('151a',pc,'LAYOUT_COMMAND_READY '+role,ROLE=role,TOOLS=REPO/'tools',PY=PY,
                     SSH_USER='none',STATE=c['state'] if role in ('gate','close') else 'none')
        c['db_log']('CHECK_TRIAL_RELAY_AND_LAYOUT',pc)
    s12=FIELD/'s12.py'
    c['machines'].give('pc5',HERE/'fieldtrial/s12.py',s12)
    later.checkfile('pc5',s12,pin(HERE/'fieldtrial/s12.py'))
    later.l.update(s12=s12)

def expiry(c,later):
    now=datetime.now(timezone.utc).replace(microsecond=0)
    chain=x509.load_pem_x509_certificates((c['public']/'chain.pem').read_bytes())
    issuer,root=chain
    issuer.verify_directly_issued_by(root)
    # The synthetic owner chooses a 30-day replacement date, bounded by the issuing CA.
    fmt='%Y-%m-%dT%H:%M:%SZ'
    later.l['grant_dates']=[d.strftime(fmt) for d in (now.replace(year=now.year+1),issuer.not_valid_after_utc,now+timedelta(days=30))]
    c['db_log']('CHECK_SYNTHETIC_REPLACEMENT_DATE')
