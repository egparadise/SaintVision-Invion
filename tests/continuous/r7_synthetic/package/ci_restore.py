"""Linux-only fixture for key classification and recovery of an abandoned restore."""
import os,pathlib,secrets,subprocess as sp,tempfile,time,uuid
import restore,supervisor
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
def keycases(root):
    for protected in (False,True):
        home=root/("protected" if protected else "plain");home.mkdir(mode=0o700)
        g=["gpg","--homedir",str(home),"--batch"]
        try:
            p=secrets.token_urlsafe(24) if protected else ""
            sp.run(g+["--pinentry-mode","loopback","--passphrase-fd","0","--quick-gen-key","fixture","rsa2048","encrypt","3d"],input=(p+"\n").encode(),check=True,capture_output=True)
            listing=sp.check_output(g+["--with-colons","--list-keys"],stderr=sp.DEVNULL,text=True)
            fpr=next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
            assert restore.key_mode(home,fpr)==("PASSPHRASE_PINENTRY" if protected else "UNPROTECTED_SECRET")
            public=root/("public-"+home.name);public.mkdir(mode=0o700)
            sp.run(["gpg","--homedir",str(public),"--batch","--import"],input=sp.check_output(g+["--export",fpr]),capture_output=True,check=True)
            try:restore.key_mode(public,fpr)
            except ValueError as e:assert str(e)=="PUBLIC_KEY_ONLY"
            else:raise AssertionError()
        finally:sp.run(["gpgconf","--homedir",str(home),"--kill","gpg-agent"],check=True)
    print("PASS private protected / unprotected / public only preflight",flush=True)

def cleanupcase(root):
    supervisor.ROOT=root/"registry";supervisor.ROOT.mkdir()
    job=supervisor.ROOT/("job-"+uuid.uuid4().hex);job.mkdir()
    unit="offline-"+job.name+".service"
    point=job/"plain";point.mkdir()
    process=sp.Popen(["sleep","90"])
    try:
        sp.run(["systemd-run","--collect","--quiet","--unit="+unit,"--description=Owned restore "+job.name,"-p","PrivateMounts=yes","-p","KillMode=control-group",
                "bash","-ec",'mount -t tmpfs tmpfs "$1"; echo synthetic > "$1/test"; sleep 90 & echo $! > "$2"; wait',"fixture",str(point),str(root/"pid")],check=True)
        for _ in range(100):
            if (root/"pid").exists():break
            time.sleep(.1)
        pid=int((root/"pid").read_text())
        assert pathlib.Path(f"/proc/{pid}").is_dir()
        supervisor.clean()
        assert not job.exists() and not pathlib.Path(f"/proc/{pid}").exists() and process.poll() is None
    finally:process.terminate();process.wait()
    print("PASS owned scope cleanup / other process preserved",flush=True)
with tempfile.TemporaryDirectory() as tmp:
    root=pathlib.Path(tmp)
    keycases(root);cleanupcase(root)

