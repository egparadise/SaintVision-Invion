from pathlib import Path
from hashlib import sha256
import subprocess as sp
HERE=Path(__file__).resolve().parent
def access(m,user,addr,registered):
    """The owner's kit in the ordinary account's folder. Names and keys as the setup tool asks for them."""
    home="/home/"+user+"/sv-access"
    m.sh("pc5","umask 077; cd /run; for n in read relay; do ssh-keygen -q -t ed25519 -N '' -C synthetic -f $n-key; done; openssl genpkey -algorithm ed25519 -out first-key.pem; openssl pkey -in first-key.pem -pubout -out first.pub")
    pin=m.sh("pc5","openssl pkey -pubin -in /run/first.pub -outform DER | sha256sum").split()[0]
    for f in sorted((HERE/"sv-access").iterdir()): m.give("pc1",f,home+"/"+f.name,"0644")
    def put(name,text): m.sh("pc1","cat >"+home+"/"+name,data=text.strip()+"\n")
    put("agent-old.pub"," ".join(registered.split()[:2]))
    for a,b in (("read-key.pub","agent-read.pub"),("relay-key.pub","relay.pub")): put(b," ".join(m.on("pc5","cat","/run/"+a).split()[:2]))
    put("bootstrap.pub",m.on("pc5","cat","/run/first.pub")); put("bootstrap.spki-sha256",pin)
    m.sh("pc1",f"chown -R {user}:{user} {home}; chmod 700 {home}; chmod 644 {home}/*; echo '{user} ALL=(ALL:ALL) NOPASSWD: ALL' >/etc/sudoers.d/trialsetup; chmod 440 /etc/sudoers.d/trialsetup; visudo -c >/dev/null")
    def proof(ctx):
        """PC5 really comes in with both new keys. The forced commands decide what runs."""
        ssh=lambda who,key,word:sp.run(["docker","exec",m.ids["pc5"],"ssh","-F","none","-T","-i","/run/"+key,"-oBatchMode=yes","-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes",
             "-oHostKeyAlgorithms=ssh-ed25519","-oUserKnownHostsFile=/run/known","-oGlobalKnownHostsFile=none","-oConnectTimeout=10",who+"@"+addr,word],capture_output=True,text=True,timeout=40)
        a,b=ssh("sv-read","read-key","disk"),ssh("sv-relay","relay-key","id")
        return a.returncode==0 and "Avail" in a.stdout and b.returncode==64 and "refused" in b.stderr
    return dict(script=home+"/sv-access.sh",pin=pin,script_sha=sha256((HERE/"sv-access/sv-access.sh").read_bytes()).hexdigest()),proof
