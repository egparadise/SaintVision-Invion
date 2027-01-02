"""One disposable host, two local Docker engines and two distinct SSH transfer accounts."""
import os,subprocess as sp,re,json,shlex,hashlib
from pathlib import Path
import s1_s4,snapshot_gate
from db_stages import cmd,docker,pin,job
from continuity import require
kit=Path(__file__).parent
def attach(c,log):
    require(os.geteuid()==0 and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and
            os.environ["GITHUB_REF"]=="refs/heads/ci/codex/short-snapshot","isolated job")
    data=json.loads((kit/"short.json").read_bytes())
    c["parts"]={(n,i):v for n,group in data.items() for i,v in enumerate(group,1)}
    c["phase"]=lambda marker:log("SNAP",marker)
    def prompt(pc,body,steps):
        require(not steps,"unexpected interactive step")
        pre={"pc3":[],"pc3-user":["runuser","-u","trialout","--"],
             "pc4-user":["unshare","--mount","--propagation","private","bash","-ec",
               'mount --bind /run/trial4/docker.sock /run/docker.sock; exec runuser -u trialrestore -- /bin/bash -s']}[pc]
        if pc!="pc4-user":pre+=["/bin/bash","-s"]
        if pc=="pc3-user":
            pre.insert(-1,"-E")
            body="trap 'echo FAILED_LINE $LINENO >&2' ERR\n"+body
        r=sp.run(pre,input=body,text=True,stdout=sp.PIPE,stderr=sp.STDOUT,timeout=480,cwd="/",
                 env={"PATH":os.environ["PATH"],"HOME":"/root","LC_ALL":"C.UTF-8","PYTHONDONTWRITEBYTECODE":"1"})
        if r.returncode:
            log("SAFE_LINES",re.findall(r"FAILED_LINE ([0-9]+)",r.stdout),len(re.findall(r"(?m)^[a-f0-9]{64}  ",r.stdout)),
                [x for x in ("ssh:","scp:","denied","not accessible","Bad owner","Connection closed","Connection reset","subsystem request failed","protocol error","No such","bad permissions","not a directory","broken pipe","Host key","changed","no matching","cannot stat","invalid user","Bad configuration","command not found","not allowed","Could not","lost connection") if x in r.stdout])
            log("SNAP_EXIT",pc,r.returncode,[x for x in ("not found","No such file","Permission denied","Traceback","not permitted","Connection refused","docker:","invalid reference","already exists","checksum did NOT match","Host key verification failed","not a git repository","invalid argument","File exists","failed to solve","failed to fetch","Temporary failure resolving","No matching distribution","not resolve","Could not resolve","not reachable","does not have a Release file","failed to authorize","failed to do request","not enough space","not available","502 Bad Gateway","TLS handshake","Unable to locate package","network is unreachable","operation not permitted","connection failed","not running","could not translate","could not connect","timeout","Stopped","중단:") if x in r.stdout],
                re.findall(r"(?:line |: line )(\d+)",r.stdout)[-6:])
        return r.returncode,r.stdout
    import pexpect
    def challenge(pc,script):
        require(pc=="pc3","challenge role")
        return pexpect.spawn("/bin/bash",["-c",script],encoding="utf8",timeout=330,echo=False)
    c.pop("sure_run")
    c.update(prompt=prompt,paste=prompt,spawn=challenge)
    blocks={n:data[n][0] for n in ("T0","191b","240a")}
    snapshot_gate.attach(c,blocks,{n:hashlib.sha256(raw.encode()).hexdigest() for n,raw in blocks.items()})
    log("SHORT_ATTACHED")
def finish(c,log):
    require(job.check_live(c,"0074_device_withdrawal")==c["move_live"],"moved db")
    log("MOVED_74")
    started=False
    def run4(body,data):
        nonlocal started
        if not started:
            cmd("bash",kit/"short_host.sh")
            started=True
        return c["prompt"]("pc4-user",body,())
    c["channels"]["pc4"]=run4
    s1_s4.restore_tools(c)
    digest="sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
    pg="postgres@"+digest
    rc,id4=run4("set -eu\ndocker pull "+pg+" >/dev/null\ndocker image inspect -f '{{.Id}}' "+pg,"")
    require(rc==0 and re.fullmatch("sha256:[0-9a-f]{64}",id4.strip()),"pc4 image")
    import pwd
    home=Path(pwd.getpwnam("trialout").pw_dir)
    settings=dict(P4="trial4",KNOWN=home/".ssh/known_hosts",KEY=home/".ssh/transfer",OUT=home/"outbox",DEST=str(Path(pwd.getpwnam("trialrestore").pw_dir)/"saintvision-share"))
    c.update(users={"pc3":"trialout"},prepare_inputs={"transfer":settings},approved_outbox=("trialout",settings["OUT"]),
             pg_ids={"pc4":id4.strip()},pg_digest=digest)
    s1_s4.snapshot(c)
    require(job.check_live(c,"0074_device_withdrawal")==c["move_live"],"changed db")
    log("S3_SNAPSHOT_RETURN_VERIFIED")

def frozen(c,log):
    import pexpect
    def spawn(pc,script):
        require(pc=="pc4-user","frozen role")
        return pexpect.spawn("/usr/bin/unshare",["--mount","--propagation","private","bash","-ec",
           'mount --bind /run/trial4/docker.sock /run/docker.sock; exec /usr/sbin/runuser -u trialrestore -- /bin/bash -c "$1"',
           "job",script],cwd="/",encoding="utf8",timeout=450,echo=False,
           env={"PATH":"/usr/bin:/bin","LC_ALL":"C.UTF-8"})
    c["spawn"]=spawn
    s1_s4.freeze74(c)
    require(job.check_live(c,"0074_device_withdrawal")==c["move_live"],"frozen DB changed")
    log("FROZEN_74_RETURN_VERIFIED")
