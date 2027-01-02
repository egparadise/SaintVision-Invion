"""Hosted continuation: the owners' recovery copies and the first ledger record, before the founding plan is made.

Two calls, as in the field. place() in the preparation, before the code list of PC2 is taken for NB-227: the tool files and
the accounts. run() once between S8 and S9: seal, store, origin. Files put on PC2 after that list would stop every key use. The install text and every seal, store and origin command are the ones in INSTALL.md and
OWNER-RECOVERY.md. The passphrases are made in this process, typed into the tool's own prompt, and never kept or printed.
A person writing them on paper, and reading one screen against another, is a stand-in here.
"""
from pathlib import Path
import base64,json,re,secrets,shlex
from contextlib import contextmanager
from job_channels import hosted
from s5_s8 import HEX,PY,cmd,need,one
from s9_s13 import WRITE,Later,digest

KIT={"owner_catalog.py":"1e8a99ff970048f737c09ffd2863ce235c1c073981d293eca25927e94c6c9e24",
     "owner_custody.py":"8007993bdb468d5544ddb16be6c98df6c436eff03eccfc7cbf819e86ff7f72bb",
     "owner_recovery.py":"fc95df439eff423c7187b13e6e925d767bcefe4e83c2da55503c743a39b6f5c7",
     "owner_restore.py":"2e94263acd447f7fdae30968319f99c33f302d32887fd387d91a070baf7daa72",
     "owner_vault.py":"8311204b12635c6f7f497a81590c6adfeac7352e897a3597af19e498dbf98d03",
     "issuance_transfer.py":"4445e595a657633cee1e0a7589060aa3240da35164c19a1c8d3abbe0cd451455",
     "SHA256SUMS":"b788c5a72a764a2b3c8a598eb64a3087dc54e86064277c3830923579d1e27002"}
INSTALL_TEXT="4be21ef7223f38517b6db294a609e6efd0885b7e83511ffaa07c31065c83e0ee"
ACCESS={"sv-access.sh":"0fb72b277734138380ce7d1298351ebe05e82e1d90e62267b128a71cabb07933",
        "sudoers-sv-issue-node2":"b3de5b0a7799d13ba0620fdba33243a0b911dc7583208413755b9f7bb7b1ad0b",
        "sudoers-sv-issue-node3":"2033ced9b07ac07489ed0ae088528d33a423de775a72327363414e500cf63eb3"}
TOOL=Path("/opt/saintvision")
SYSTEM="/usr/bin/python3"
SOURCE=Path("/root/owner-recovery-kit")

# On Windows both names are the one protected folder and main() picks the PC5 side by the system. The role is Linux, so this
# sets the same folder and calls the same functions with the same words.
OWNER5="""import node_offline_renewal as regular
regular.TRUST=win.TRUST
sys.path.insert(0,str(win.TRUST))
import issuance_transfer as t
import owner_vault as vault
t.TRUST=win.TRUST
t.EX=win.TRUST/'issuance'/'exchange'
word,*rest=sys.argv[1:]
if word=='probe':
    import subprocess
    site=t.parse(t.read(t.TRUST/'issuance-transfer.json'))[rest[0]]
    from renewal_relay import ssh
    line=ssh(site)
    line[-1]='/opt/saintvision/issuance-transfer-'+rest[0]
    done=subprocess.run(line,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=40)
    assert done.returncode==1 and done.stderr.startswith('STOP: transfer not confirmed (') and not done.stdout,(done.returncode,done.stderr[-200:])
    print('ENTRY_REFUSED',rest[0])
    raise SystemExit
assert sys.stdin.isatty()
if word=='seal': vault.seal(t,'pc5',*rest)
elif word=='store': vault.store(t,*rest)
elif word=='move': t.client(*rest)
elif word=='backup': t.backup(*rest)
else: raise SystemExit(2)
"""
# What NB-T1 sets in the field terminal. Without it Python leaves cache folders that the next NB-227 takes for a change.
PLAIN="export PYTHONDONTWRITEBYTECODE=1\n"
FOLDERS="""import os,sys,pathlib
os.umask(0o077)
for name in sys.argv[1:]:
    p=pathlib.Path(name)
    assert p.is_absolute() and not p.is_symlink()
    p.mkdir(mode=0o700,parents=True,exist_ok=True)
    assert p.resolve()==p and p.stat().st_uid==0
    p.chmod(0o700)
print('FOLDERS_READY')
"""
TREES="""set -eu
for d in tools deploy/lan; do test -d "$TOOL/$d" && test ! -L "$TOOL/$d" || exit 2; done
"$SYSTEM" -EsB -c 'import sys;sys.path[:0]=sys.argv[1:];import node_offline_renewal' "$TOOL/tools" "$TOOL/deploy/lan"
echo TREES_READY
"""
SERVER="""set -eu
mkdir -p /run/sshd
test -s /etc/ssh/ssh_host_ed25519_key || ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key
ss -Hltn 'sport = :22' | grep -q . || /usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=no
ss -Hltn 'sport = :22' | grep -q .
cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub
echo SERVER_READY
"""
ENTRY="""set -eu
umask 022
F="$TOOL/issuance-transfer-$SLOT"
test ! -e "$F" && test ! -L "$F" || exit 2
printf '#!/bin/sh\\nexec /usr/bin/python3 -EsB /opt/saintvision/issuance_transfer.py %s\\n' "$SLOT" >"$F"
chmod 755 "$F"
! id sv-issue >/dev/null 2>&1 || exit 3
account sv-issue "/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C sudo -n /opt/saintvision/issuance-transfer-$SLOT" "$KEY" "$FROM"
visudo -cf "$RULES" >/dev/null
install -o root -g root -m 0440 "$RULES" /etc/sudoers.d/sv-issue
visudo -c >/dev/null
! id -nG sv-issue | tr ' ' '\\n' | grep -Eqx 'sudo|admin|docker|lxd|root|adm|disk'
echo ENTRY_READY
"""
HOLDER="""set -eu
id "$U" >/dev/null
H="$(getent passwd "$U" | cut -d: -f6)"
install -d -o "$U" -g "$U" -m 700 "$H/.ssh" "$H/sv-recovery"
K="$H/.ssh/authorized_keys"
test ! -L "$K"
touch "$K"
! grep -qF -- "$KEY" "$K" || exit 2
printf 'from="%s",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ssh-ed25519 %s sv-owner\\n' "$FROM" "$KEY" >>"$K"
chown "$U:$U" "$K"
chmod 600 "$K"
echo HOLDER_READY
"""

def collect(kit,access):
    """Local builder. The approved files and the install text, by hash."""
    files={n:(Path(kit)/n).read_bytes() for n in KIT}
    need({n:digest(v) for n,v in files.items()}==KIT,"recovery kit")
    text,=re.findall(r"(?ms)^```bash\n(.*?)^```$",(Path(kit)/"INSTALL.md").read_bytes().decode("utf8"))
    need(digest(text.encode())==INSTALL_TEXT,"install text")
    rules={n:(Path(access)/n).read_bytes() for n in ACCESS}
    need({n:digest(v) for n,v in rules.items()}==ACCESS,"account kit")
    return dict(files=files,install=text,access=rules)

def variables(**kw):
    return "".join(k+"="+shlex.quote(str(v))+"\n" for k,v in kw.items())

class KeyUse:
    """NB-167 around one key use on PC2."""
    HELD="if [ -e /var/lib/sv-keytime/held ]; then echo HELD; elif [ ! -L /var/lib/sv-keytime/held ]; then echo FREE; fi"
    STOPPED="멈추는 것:"        # the tool's own line, printed after it wrote the record and before it stops anything

    @contextmanager
    def key_use(self):
        """Taken back only when this call's own answer says that it stopped something. An answer that never came, or a record
        seen afterwards, does not show whose it is: then nothing is released and everything stops as it is."""
        words=dict(ACCESS=self.f["access"])
        need(self.call("pc2",self.HELD).strip()=="FREE","a key-use lock was left before this step")
        release=lambda:self.nb("167","pc2","RELEASED",STEP="release",**words)
        try:rc,text=self.invoke("pc2","167",dict(STEP="hold",**words))
        except Exception:raise RuntimeError("no answer to the key-use hold on PC2; nothing was released") from None
        if rc or "KEY_USE_CLEAR" not in text:
            if self.STOPPED in text:release()
            raise RuntimeError("key use on PC2 is not clear")
        fault=None
        try:yield
        except BaseException as error:
            fault=error
            raise
        finally:
            try:release()
            except Exception:
                print("KEY_USE_RELEASE_FAILED",flush=True)
                if fault is None:raise

class Kit:
    """The preparation half. Needs c["owner_sources"] from collect, c["users"], and c["address"]: pc1 to pc4 as PC5 reaches them.
    c["pc5_seen"] is PC5's own address as each of the four sees it, because PC1 may be on another link."""
    def __init__(self,c,five):
        self.c=c
        self.k=c["owner_sources"]
        self.a=c["address"]
        self.seen=c["pc5_seen"]
        self.five=Path(five)
        linux={"pc"+str(i) for i in range(1,5)}
        need(self.five.is_absolute() and set(self.a)==set(self.seen)==linux and len(set(self.a.values()))==4,"addresses")

    def call(self,pc,script,marker=None):
        rc,text=self.c["channels"][pc](script,"")
        need(rc==0 and (marker is None or marker in text),"preparation "+pc)
        return text

    def place(self,pc,path,raw):
        rc,_=self.c["channels"][pc](cmd(PY,"-I","-c",WRITE,path,digest(raw)),base64.b64encode(raw).decode())
        need(rc==0,"place "+pc)

    def install(self):
        for pc in ("pc2","pc3","pc5"):
            for name,raw in self.k["files"].items():self.place(pc,SOURCE/name,raw)
        for pc in ("pc2","pc3"):
            self.call(pc,variables(TOOL=TOOL,SYSTEM=SYSTEM)+TREES,"TREES_READY")
            text=self.call(pc,"cd "+shlex.quote(str(SOURCE))+"\n"+self.k["install"])
            need(all(text.count(str(TOOL/n)+": OK")==1 for n in KIT if n!="SHA256SUMS"),"installed kit "+pc)
        for name,raw in self.k["files"].items():
            if name!="SHA256SUMS":self.place("pc5",self.five/name,raw)      # NTFS copy on the real PC5: new files only, same bytes

    def connect(self):
        """One transfer key for PC2 and PC3, the owner's own key for PC1 and PC4. Every host key is pinned on PC5."""
        home=Path(self.call("pc5",'printf "%s\\n" "$HOME"').strip())
        keys=home/"SvSsh"
        self.call("pc5",cmd(PY,"-I","-c",FOLDERS,keys),"FOLDERS_READY")
        key={}
        for name in ("issue","owner"):
            self.call("pc5","test ! -e "+shlex.quote(str(keys/name))+" || exit 2\n"+cmd("ssh-keygen","-q","-t","ed25519","-N","","-C","synthetic","-f",keys/name))
            key[name]=one("^ssh-ed25519 ([A-Za-z0-9+/=]+)(?: |$)",self.call("pc5",cmd("cat",str(keys/name)+".pub")))
        sites={}
        for i in range(1,5):
            pc,slot="pc"+str(i),"node"+str(i)
            host=one("^(ssh-ed25519 [A-Za-z0-9+/=]+)$",self.call(pc,SERVER,"SERVER_READY"))
            alias="sv-"+slot+"-"+("issue" if i in (2,3) else "owner")
            known=keys/("known-"+alias)
            self.place("pc5",known,(alias+" "+host+"\n").encode())
            sites[slot]=dict(host=self.a[pc],port=22,alias=alias,knownHosts=str(known),user="sv-issue" if i in (2,3) else self.c["users"][pc],
                             identity=str(keys/("issue" if i in (2,3) else "owner")))
        account=re.search(r"(?ms)^account\(\) \{.*?^\}\n",self.k["access"]["sv-access.sh"].decode("utf8"))[0]
        for slot in ("node2","node3"):
            pc,rules="pc"+slot[-1],"sudoers-sv-issue-"+slot
            self.place(pc,SOURCE/rules,self.k["access"][rules])
            self.call(pc,account+variables(SLOT=slot,KEY=key["issue"],FROM=self.seen[pc],RULES=SOURCE/rules,TOOL=TOOL)+ENTRY,"ENTRY_READY")
        for slot in ("node1","node4"):
            self.call("pc"+slot[-1],variables(U=self.c["users"]["pc"+slot[-1]],KEY=key["owner"],FROM=self.seen["pc"+slot[-1]])+HOLDER,"HOLDER_READY")
        for name,slots in (("issuance-transfer.json",("node2","node3")),("recovery-owners.json",("node1","node4"))):
            self.place("pc5",self.five/name,json.dumps({s:sites[s] for s in slots},sort_keys=True,separators=(",",":")).encode())

    def run(self):
        need("owner_kit" not in self.c and "pc2_review" not in self.c,"the kit comes before the code list of PC2")
        self.install()
        self.connect()
        self.c["owner_kit"]=self.five
        print("OWNER_KIT_PLACED",flush=True)
        return True

class Owner(KeyUse,Later):
    """The half at the end of S8. Nothing is placed here."""
    def own5(self,word,*args):
        return self.pc5("inline",OWNER5,word,*args)

    def reach(self):
        """Both transfer entries answer now, with an empty request they must refuse. Otherwise a wrong key or pin would show only in S14."""
        for role in ("node2","node3"):
            rc,text=self.c["channels"]["pc5"](self.own5("probe",role),"")
            need(rc==0 and "ENTRY_REFUSED "+role in text,"transfer entry "+role)

    def run(self):
        c=self.c
        need("owner_custody" not in c,"recovery already prepared")
        need(c.get("owner_kit")==self.five,"the kit was not placed in the preparation")
        tenant,epoch=c["tenant"],c["epoch"]
        issuance=c["trust"]/"issuance"
        for pc,names in (("pc2",[issuance/"exchange",issuance/"sealed"]),("pc3",[issuance/"exchange",issuance/"recovery"/tenant]),
                         ("pc5",[self.five/"issuance/exchange",self.five/"issuance/sealed"])):
            self.call(pc,cmd(PY,"-I","-c",FOLDERS,*names),"FOLDERS_READY")
        box={}
        def seal(pc,script):
            words=secrets.token_hex(16)
            box[pc]=one("^Sealed "+pc+" ("+HEX+")$",self.talk(pc,script,[("Separate recovery passphrase: ",words),("Repeat recovery passphrase: ",words)]))
        with self.key_use():
            self.nb("227","pc2",**self.f["code_check"])
            seal("pc2",PLAIN+cmd(SYSTEM,TOOL/"owner_custody.py","seal",tenant))
        seal("pc5",self.own5("seal",tenant))
        for pc,keeper in (("pc2","pc4"),("pc5","pc1")):
            text=self.talk("pc5",self.own5("store",pc,box[pc]),[("Compare with the owner screen and enter STORE: ","STORE")],"Stored "+pc+" "+box[pc])
            need(one("^"+pc+" (\\S+ "+HEX+")$",text)==tenant+" "+box[pc],"stored name")
            user=self.c["users"][keeper]
            kept=self.call(keeper,"sha256sum -- \"$(getent passwd "+shlex.quote(user)+" | cut -d: -f6)/sv-recovery/"+pc+"-"+box[pc]+".box\"")
            need(kept.split()[0]==box[pc],"kept copy")
        self.reach()
        origin=one("^New origin ("+HEX+")$",self.talk("pc3",cmd(SYSTEM,TOOL/"owner_custody.py","origin",tenant,epoch,box["pc2"],box["pc5"])))
        # Outside PC3, as the procedure asks.
        self.write5(self.five/"handover/recovery-origin.json",json.dumps(dict(box,origin=origin),sort_keys=True).encode())
        c["owner_custody"]=dict(box,origin=origin)
        print("OWNER_CUSTODY_READY",flush=True)
        return True

def place(ctx,five):
    hosted()
    return Kit(ctx,five).run()

def run(ctx):
    hosted()
    return Owner(ctx).run()
