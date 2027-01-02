"""A0 and A1 for the disposable Linux job. No operational users or keys."""
import hashlib,ipaddress,json,re,secrets,shlex
from pathlib import Path,PurePosixPath
from job_channels import hosted
from continuity import require
from s5_s8 import cmd,PY

HERE=Path(__file__).parent
BUNDLE="8b3b7967d5a888a973f27869f3804fdeaa6e4490dddf5180fa38fbf166fe5ea7"
ROUND="e7c806ddae8c8693df80cd9e3699d8ae384c407ca8b2d8ac2a52fae0f71c612f"
FIVE="691e5f32dc9e0819fd55e7393ca9cab3f60387b6e6eca06aaf4383ba76c5f59d"
LOGIN="0568ddd18cfe89801eca79d88ee8cd1c35b29a11a826bfa03cf9dd42b3015f6d"
PCS=("pc2","pc3","pc1","pc4")
USERS=dict(pc1="trialuser",pc2="trialuser",pc3="trialsetup",pc4="trialsetup")
ROOT=PurePosixPath("/root/SaintVisionIssuance")
TOOL=PurePosixPath("/root/SaintVisionIssuance/field/fieldtrial/sv_round.py")

def digest(data):return hashlib.sha256(data).hexdigest()
def fetch(p,h):
    b=p.read_bytes()
    require(not p.is_symlink() and digest(b)==h,"wrong approved relay tool")
    return b.decode("utf8")

def kit(access):
    sums=fetch(access/"SHA256SUMS",BUNDLE)
    data={"SHA256SUMS":sums}
    for line in sums.splitlines():
        h,n=line.split()
        require(re.fullmatch("[a-zA-Z0-9_.-]+",n) and n not in data,"access filename")
        data[n]=fetch(access/n,h)
    require(digest(data["sv-round"].encode())==ROUND,"sv-round version")
    return data

def platform_ps(text):
    for name in ("ssh","ssh-keygen"):
        windows="$env:SystemRoot\\System32\\OpenSSH\\"+name+".exe"
        require(text.count(windows)==1,"PowerShell executable")
        text=text.replace(windows,"/usr/bin/"+name)
    return text.replace('"$keys\\','"$keys/').replace('"$trust\\','"$trust/')

def run(c,pc,script,data=""):
    rc,out=c["channels"][pc]("set -euo pipefail\numask 077\n"+script,data)
    require(rc==0,"relay fixture "+pc)
    return out.strip()

def put(c,pc,path,data):
    require(path.is_absolute() and ".." not in path.parts,"relay input")
    q=shlex.quote(str(path))
    require(run(c,pc,"set -C\ncat >"+q+"\nsha256sum <"+q,data).split()==[digest(data.encode()),"-"],"input copy")

def address_table(c):
    rows=[]
    for pc in PCS:
        addr=str(ipaddress.IPv4Address(c["address"][pc]))
        src=str(ipaddress.IPv4Address(c["pc5_seen"][pc]))
        require(addr!=src and addr not in [x["host"] for x in rows],"distinct roles")
        rows.append(dict(slot="node"+pc[-1],user=USERS[pc],host=addr,owner=pc in ("pc1","pc4")))
    return rows

def five(c):
    require(c["owner_kit"]==ROOT,"owner kit")
    rows=address_table(c)
    ps=platform_ps(fetch(HERE/"relay/Test-NewLogin.ps1",LOGIN))
    require("'node2', 'node3', 'node1', 'node4'" in ps and "recovery-owners.json" in ps,"A0 order and recovery table")
    run(c,"pc5",r"""
mkdir -m700 /root/relay-trial /root/SvSsh
install -d -m700 /root/.ssh
test -z "$(ls -A /root/.ssh)"
ln -s /run/trial-login /root/.ssh/trial-login
for k in read relay owner issue; do ssh-keygen -q -t ed25519 -N '' -C disposable -f /root/SvSsh/$k; done
test ! -e /run/first-key.pem
openssl genpkey -algorithm ed25519 -out /run/first-key.pem
openssl pkey -in /run/first-key.pem -pubout -out /run/first.pub
""")
    require(run(c,"pc5","sha256sum <"+str(TOOL)).split()[0]==FIVE,"314 relay input")
    put(c,"pc5",PurePosixPath("/root/relay-trial")/"A0.ps1",ps)
    put(c,"pc5",PurePosixPath("/root/relay-trial")/"hosts.in",json.dumps(rows))
    files={}
    for name,key in (("relay.pub","relay"),("agent-read.pub","read"),("owner.pub","owner"),("issue.pub","issue"),("agent-old.pub","/run/trial-login")):
        target=key if key.startswith("/") else "/root/SvSsh/"+key
        public=run(c,"pc5","cut -d' ' -f1,2 "+target+".pub")
        require(re.fullmatch("ssh-ed25519 [A-Za-z0-9+/]{68}",public),"trial public key")
        files[name]=public+"\n"
    files["bootstrap.pub"]=run(c,"pc5","cat /run/first.pub")+"\n"
    files["bootstrap.spki-sha256"]=run(c,"pc5","openssl pkey -pubin -in /run/first.pub -outform DER | sha256sum").split()[0]+"\n"
    require(re.fullmatch("[0-9a-f]{64}\n",files["bootstrap.spki-sha256"]),"bootstrap pin")
    return files

A0="""set -eu
umask 077
cd /root/relay-trial
export USERPROFILE=/root TERM=dumb
exec pwsh -NoLogo -NoProfile -NonInteractive -Command '
function Read-Host([string]$Prompt) {
    [Console]::WriteLine($Prompt)
    $answer=[Console]::ReadLine()
    if ($null -eq $answer) {throw "input closed"}
    if ($answer -ceq "TRIAL_CLOSE_AT_NODE4") {
        if (-not ($Prompt.Trim().StartsWith("[node4] ") -and $Prompt.EndsWith(" Enter"))) { throw "wrong pause" }
        [Environment]::Exit(42)
    }
    return $answer
}
& ./A0.ps1 -List ./hosts.in -ReadKey /root/SvSsh/read
'
"""

def complete(ch):
    import pexpect
    ch.expect(pexpect.EOF,timeout=60)
    ch.close()
    require(ch.exitstatus==0,"terminal exit")

def wait(ch,s):
    ch.expect_exact(s,timeout=100)

def local_signin(c,pc,user,word):
    # A fresh controlling terminal keeps login's tty reopen separate from docker exec.
    hosted()
    require(pc in ('pc2','pc3') and user==USERS[pc],'local account')
    phase=c.get("phase",lambda label:None)
    phase("local-program-"+pc)
    run(c,pc,"test -x /bin/login && test -x /usr/bin/script && test -r /etc/pam.d/login")
    phase("local-journal-"+pc)
    run(c,pc,"systemctl is-active --quiet systemd-journald.service")
    phase("local-tty-"+pc)
    script="export LC_ALL=C\nexec /usr/bin/script --quiet --return --echo never --command 'exec /bin/login' /dev/null"
    with c["spawn"](pc,script) as ch:
        wait(ch,"login: ")
        phase("local-user-"+pc)
        ch.sendline(user)
        wait(ch,"Password:")
        phase("local-auth-"+pc)
        ch.sendline(word)
        ch.expect(r"(?m)^[^\r\n]*\$ ",timeout=100)
        phase("local-shell-"+pc)
        ch.sendline("test \"$(id -un)\" = "+user+" && printf 'LOCAL_%s\\n' SESSION; exit")
        wait(ch,"LOCAL_SESSION")
        complete(ch)

def prepare_user(c,pc,files):
    u=USERS[pc]
    home=Path("/home")/u
    folder=home/"sv-access"
    src=c["pc5_seen"][pc]
    if pc=="pc1":
        require(c["pc1_recheck"](c) is True and c["pc1_access"]=="REGISTERED","second PC1 read")
    if u=="trialsetup":
        run(c,pc,"! id trialsetup >/dev/null 2>&1 || exit 2\nuseradd -m -s /bin/bash trialsetup")
    require(run(c,pc,"getent passwd "+u+" | cut -d: -f6")==str(home),"installer home")
    if pc!="pc1":
        run(c,pc,f"install -d -m700 -o {u} -g {u} {home}/.ssh")
        put(c,pc,home/".ssh/authorized_keys",'restrict,from="'+src+'" '+files["agent-old.pub"])
        run(c,pc,f"chown {u}:{u} {home}/.ssh/authorized_keys")
    run(c,pc,"mkdir -m700 "+str(folder))
    inputs=kit(HERE/"sv-access")
    inputs.update({k:v for k,v in files.items() if k!=("issue.pub" if pc in ("pc1","pc4") else "owner.pub")})
    if pc=="pc3":
        pub=c["screen_public"]
        require(pub==c["private"]/"screen.pub" and not pub.is_symlink() and
            run(c,pc,cmd("ssh-keygen","-lf",pub)).split()[1]==c["screen_key_pin"],"screen public pin")
        inputs["screen.pub"]=pub.read_text("ascii")
    for name,text in inputs.items():put(c,pc,folder/name,text)
    run(c,pc,f"cd {folder}\nsha256sum --strict --quiet -c SHA256SUMS\nchown -R {u}:{u} {folder}")
    run(c,pc,"install -d -m755 /run/sshd\nsshd -t\nif ! ss -Hltn 'sport = :22' | grep -q .; then /usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=no; fi")
    host=run(c,pc,"cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub")
    require(re.fullmatch("ssh-ed25519 [A-Za-z0-9+/]{68}",host),"host public")
    print_id=run(c,pc,"ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub").split()[1]
    return folder,host,print_id

def sudo_auth(ch,pc,user,word,phase,stage):
    import pexpect
    require(user==USERS[pc],"installer account")
    forms=[r"(?m)^"+re.escape(prompt)+r"[ ]*$" for prompt in
           ("[sudo] password for "+user+":","[sudo: authenticate] Password:")]
    def mark(kind):phase("A1-"+stage+"-"+kind+"-"+pc)
    try:
        index=ch.expect(forms+["a terminal is required","no tty present","not in the sudoers",
            "is not allowed to","Sorry, try again","authentication failure","이 장비의 접속 지문:",
            "기다리는 중: 새로 로그인한 기록"],timeout=100)
    except (pexpect.EOF,pexpect.TIMEOUT) as exc:
        tail=ch.before or ""
        kind="eof" if isinstance(exc,pexpect.EOF) else "timeout"
        if "assword" in tail:kind+="-other-prompt"
        elif "sudo" in tail:kind+="-sudo"
        mark(kind)
        raise
    if index>=len(forms):
        mark(("no-tty","no-tty","policy","policy","retry","denied","skipped","skipped")[index-len(forms)])
        raise RuntimeError("expected sudo authentication")
    mark(("classic","rs")[index])
    ch.sendline(word)

def site(c,pc,ps,files):
    slot="node"+pc[-1]
    u=USERS[pc]
    phase=c.get("phase",lambda label:None)
    phase("A0-prompt-"+pc)
    wait(ps,"["+slot+"] 그 PC의 창에 '기다리는 중: 새 열쇠로 들어온 기록'이 보이면 Enter")
    phase("A1-prepare-"+pc)
    folder,host,fp=prepare_user(c,pc,files)
    phase("A1-setup-"+pc)
    old,new=("Az4!"+secrets.token_hex(24) for _ in range(2))
    # Only a local fixture account, never runner, trialcopy or trialrestore.
    run(c,pc,f"test $(id -u {u}) -ne 0\n! id -nG {u} | tr ' ' '\\n' | grep -qx sudo || exit 3")
    try:
        run(c,pc,f"chpasswd\nadduser {u} sudo >/dev/null",u+":"+old+"\n")
        tool=run(c,pc,"LC_ALL=C sudo --version | sed -n '1p'")
        phase("A1-sudo-"+("rs" if "sudo-rs" in tool.lower() else "classic" if "sudo version" in tool.lower() else "unknown")+"-"+pc)
        script="test -t 0 && test -t 1 && test -t 2 && tty -s && printf 'INSTALL_TTY_OK\\n' || exit 2\n"+cmd("runuser","-u",u,"--","env","LC_ALL=C","SV_WAIT=2","bash",folder/"sv-access.sh","setup",slot,c["pc5_seen"][pc])
        with c["spawn"](pc,script) as ch:
            wait(ch,"INSTALL_TTY_OK")
            phase("A1-tty-"+pc)
            sudo_auth(ch,pc,u,old,phase,"initial")
            wait(ch,"이 장비의 접속 지문: "+fp)
            wait(ch,"발급 허가 공개키 해시의 마지막 8글자를 적으세요: ")
            ch.sendline(files["bootstrap.spki-sha256"].strip()[-8:])
            wait(ch,"기다리는 중: 새 열쇠로 들어온 기록")
            phase("A0-confirm-"+pc)
            ps.sendline("")
            wait(ps,"마지막 8글자")
            ps.sendline(fp[-8:])
            wait(ps,"["+slot+"] NEW LOGIN OK")
            require(run(c,"pc5","cat "+str(ROOT/(slot+".known")))==slot+" "+host,"full host pin")
            wait(ch,"나중이면 Enter: ")
            from kit_hosted import place
            place(c,pc,"cut")
            ch.sendline("CUT")
            wait(ch,"OLD KEY REMOVED")
            for prompt_text,word in [("Current password:",old),("New password:",new),("Retype new password:",new)]:
                wait(ch,prompt_text)
                ch.sendline(word)
            wait(ch,"방금 정한 비밀번호로 관리자 확인을 합니다.")
            sudo_auth(ch,pc,u,new,phase,"renewed")
            wait(ch,"기다리는 중: 새로 로그인한 기록")
            wait(ps,"하면 LATER")
            ps.sendline("")
            if pc in ("pc2","pc3"):local_signin(c,pc,u,new)
            wait(ps,"["+slot+"] LOGIN CHECK OK")
            wait(ch,"SETUP OK "+slot+".")
            complete(ch)
    finally:
        check=f"id -nG {u} | tr ' ' '\\n' | grep -qx sudo"
        run(c,pc,f"if {check}; then deluser {u} sudo >/dev/null; fi")
        require("sudo" not in run(c,pc,"id -nG "+u).split(),"installer group removal")
    require(run(c,pc,"cat /etc/saintvision/sv-approval/slot")==slot and
            run(c,pc,"sha256sum </usr/local/sbin/sv-round").split()==[ROUND,"-"],"installed role")
    if pc=="pc3":
        require(run(c,pc,"/usr/local/sbin/sv-screen check")=="SCREEN CLOSED","screen gate")
    c["relay_pins"][slot]=host

def validate(c,tables):
    require(set(tables)=={"relay-hosts.json","hosts.json","issuance-transfer.json","recovery-owners.json"},"table set")
    require(tables["relay-hosts.json"]=={"hosts":tables["hosts.json"]},"relay table pair")
    for name,pcs,key in [("hosts.json",PCS,"relay"),("issuance-transfer.json",PCS[:2],"issue"),("recovery-owners.json",PCS[2:],"owner")]:
        expected={}
        for pc in pcs:
            slot="node"+pc[-1]
            expected[slot]=dict(host=c["address"][pc],port=22,user=USERS[pc] if key=="owner" else "sv-"+key,
                alias=slot,knownHosts=str(ROOT/(slot+".known")),identity="/root/SvSsh/"+key)
        require(tables[name]==expected,"connection table mismatch")

def install(c,m):
    hosted()
    require(c.get("pc1_access")=="REMOVED" and "pc2_review" not in c and "relay_pins" not in c
            and set(c["stopped_nodes"])==set(PCS) and c["s0_result"]["admin_cleared"] is True,"S3 before inventory")
    return first_three(c)

def first_three(c):
    hosted()
    c.update(relay_users=dict(USERS),relay_pins={})
    files=five(c)
    c["relay_public"]=files
    with c["spawn"]("pc5",A0) as ps:
        for pc in PCS[:3]:site(c,pc,ps,files)
        wait(ps,"[node4] 그 PC의 창에 '기다리는 중: 새 열쇠로 들어온 기록'이 보이면 Enter")
        # The inventory window stops the PC5 container. Resume via A0's -Start.
        c["phase"]("A0-close-before-pc4")
        ps.sendline("TRIAL_CLOSE_AT_NODE4")
        import pexpect
        ps.expect(pexpect.EOF,timeout=20)
        ps.close()
        require(ps.exitstatus==42,"explicit node4 pause")
    run(c,"pc5","test ! -e /root/SaintVisionIssuance/relay-hosts.json")
    c["surrogates"].append("A0 PowerShell Core SSH paths on Linux, generated trial keys, simulated human comparisons and local console login")
    return True

def finish(c,m):
    hosted()
    require(set(c["relay_pins"])=={"node1","node2","node3"} and "pc2_review" in c
            and "founding_restore" in c and "relay_tables_ready" not in c,"PC4 after restore")
    return last_and_probe(c)

def last_and_probe(c):
    hosted()
    with c["spawn"]("pc5",A0.replace(" -ReadKey"," -Start node4 -ReadKey")) as ps:
        site(c,"pc4",ps,c["relay_public"])
        wait(ps,"CONNECTION TABLES READY")
        wait(ps,"ALL LOGIN CHECKS DONE")
        complete(ps)
    for slot,host in c["relay_pins"].items():
        require(run(c,"pc5","cat "+str(ROOT/(slot+".known")))==slot+" "+host,"pinned key changed")
    names=("relay-hosts.json","hosts.json","issuance-transfer.json","recovery-owners.json")
    tables={}
    for name in names:
        path=ROOT/name
        tables[name]=json.loads(run(c,"pc5","cat "+str(path)))
        canonical=json.dumps(tables[name],sort_keys=True,separators=(",",":")).encode()
        require(run(c,"pc5","sha256sum <"+str(path)).split()==[digest(canonical),"-"],"table serialization")
    validate(c,tables)
    require(run(c,"pc5",round_command(c,"probe"))=="FOUR_LISTS","remote handover lists")
    c.setdefault("middle",{}).update(round=TOOL,sites=ROOT/"hosts.json")
    return True

DRIVER="""import sys,runpy
from pathlib import Path,PurePosixPath
repo=Path(sys.argv[1])
sys.path[:0]=[str(repo/'tools'),str(repo/'deploy/lan')]
import node_bootstrap_windows as win,node_offline_renewal as regular
assert win.TRUST.samefile('/etc/saintvision')
regular.TRUST=win.TRUST
sys.argv=sys.argv[2:]
if sys.argv[1]=='probe':
    t=runpy.run_path(sys.argv[0])
    cfg=t['config'](nodes=False)
    for slot in t['LINUX']:
        answer=t['call'](cfg,slot,'handover-list')
        assert answer['slot']==slot and isinstance(answer['sets'],dict)
    print('FOUR_LISTS')
else:runpy.run_path(sys.argv[0],run_name='__main__')
"""

def round_command(c,action):
    require(action in ("probe","carry","gather") and (action=="probe" or
            c.get("relay_tables_ready") is True and c["middle"]["round"]==TOOL),"tables required before carry")
    return "test \"$(sha256sum <"+str(TOOL)+")\" = '"+FIVE+"  -' && "+cmd(PY,"-IB","-c",DRIVER,c["prepared"]["pc5"]["repo"],TOOL,action)

CLOCK_PIN="81f986aac9ddab55649abc34f5101d38197e388c03a8f1ddee2993b4720c4782"

def clock_script(raw):
    require(digest(raw.encode())==CLOCK_PIN,"NB-279 source")
    # Keep table, key, pins, stopwatch, bounds and verdict. Linux has no w32tm.
    a=raw.index("function Read-ClockStatus")
    b=raw.index("function Check-ClockStatus")
    d=raw.index("function Read-ClockHost")
    e=raw.index("function Get-ClockNow")
    status="""function Read-ClockStatus {
  foreach ($i in 0..15) {
    switch ($i) {
      0 {'Leap: 0 (trial)'}
      1 {'Stratum: 2 (trial)'}
      7 {'Source: trial'}
      11 {'State: 2 (trial)'}
      14 {'Error: 0 (trial)'}
      default {'trial'}
    }
  }
}
"""
    host="""function Read-ClockHost($ip,$slot,$pin) {
  [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
  $slot
  'Linux'
  'trial'
  'NTPSynchronized=yes'
}
"""
    body=raw[:a]+status+raw[b:d]+host+raw[e:]
    return body.replace("<A0의 ReadKey 절대 경로>","/root/SvSsh/read")

def clock_check(c,stage):
    hosted()
    require(c["relay_tables_ready"] is True,"NB-279 before A0")
    c["phase"](stage+"-NB-279")
    script=clock_script(c["parts"]["279",1])
    c["surrogates"].append(stage+" NB-279 Linux pwsh with synthetic W32Time and SSH clock rows, no physical clock evidence")
    out=run(c,"pc5","export USERPROFILE=/root TERM=dumb\nexec pwsh -NoLogo -NoProfile -NonInteractive -Command "+shlex.quote(script))
    lines=out.splitlines()
    require(len(lines)==5 and lines[-1]=="CLOCK_OK 5" and
            all(line.startswith(f"PC{i} PC5 기준 차이 ") and line.endswith(", NTPSynchronized=yes")
                for i,line in enumerate(lines[:-1],1)),"NB-279 incomplete result")
