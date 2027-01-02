"""Synthetic runner only. Never print permits, credentials or journal bodies."""
from pathlib import Path
import sys

node = Path("services/node-agent")


def mounts():
    src = (node / "cmd/inv-node/testdata/fixed_floor_host.py").read_text().split("        original = start()")[0]
    # Use the existing ephemeral PKI and the release image builder.
    src = src.replace('def start():', '''def start():
            nonlocal name
            name = "trial-" + secrets.token_hex(8)''')
    src = src.replace('"--mount", f"type=bind,source={config},target=/config,readonly",\n                            "--mount", f"type=bind,source={state},target=/state",', '*sources,')
    assert '*sources,' in src
    src += '''
        from node_fixed_files import checked_file
        for index in range(5):
            if index<4:
                trial = root / ("slot"+str(index))
                subprocess.run(["cp","-a",config,trial],check=True)
                sources = ["--mount",f"type=bind,source={trial},target=/config,readonly,bind-propagation=rprivate",
                           "--mount",f"type=bind,source={trial}/state,target=/state,bind-propagation=rprivate"]
            else:
                vol = docker("volume","create").stdout.decode().strip()
                cleanup.callback(docker,"volume","rm",vol)
                path = Path(json.loads(docker("volume","inspect",vol).stdout)[0]["Mountpoint"])
                trial = path/"config"
                subprocess.run(["cp","-a",config,trial],check=True)
                sources = ["--mount",f"type=volume,src={vol},dst=/config,volume-nocopy,volume-subpath=config,readonly",
                           "--mount",f"type=volume,src={vol},dst=/state,volume-nocopy,volume-subpath=config/state"]
            journal = trial/"state/journal"
            for attempt in range(2):
                cid = start()
                record = json.loads(docker("inspect",cid).stdout)[0]
                proc = Path("/proc")/str(record["State"]["Pid"])
                status = dict(line.split(":",1) for line in (proc/"status").read_text().splitlines() if ":" in line)
                assert int(status["Seccomp"])==2 and int(status["NoNewPrivs"])==1
                assert int(status["CapEff"],16)==0 and record["HostConfig"]["ReadonlyRootfs"]
                assert {m["Destination"]:m["RW"] for m in record["Mounts"]}=={"/state":True,"/config":False}
                fd = os.open(journal,os.O_DIRECTORY|os.O_RDONLY)
                try:
                    for key in ("identity.json",".peer-policy"):
                        body, info = checked_file(fd,key)
                        assert body and info.st_uid==info.st_gid==1000 and info.st_nlink==1 and info.st_mode&0o7777==0o600
                finally:
                    os.close(fd)
                docker("rm","-f",cid)
            print("restricted node start and restart",index+1,"ok",flush=True)
main(*(Path(arg) for arg in sys.argv[2:]))
'''
    exec(compile(src, "restricted-node", "exec"), {})


def observation():
    # A second process checks the same crash snapshot over the product TLS
    # handler, using the existing synthetic engine, without changing the source.
    rt = node / "runtime"
    tr = node / "transport"
    test = rt / "initial_linux_test.go"
    text = test.read_text().replace('for marker, want := range', '''
    if kind=="intent" || kind=="receipt" || kind=="stopped" || kind=="fence" {
        probe:=exec.Command(os.Getenv("TRIAL_HTTP"),"-test.run=^TestTrialObservation$")
        probe.Env=append(os.Environ(),"TRIAL_SOURCE="+base,"TRIAL_KIND="+kind)
        if out,err:=probe.CombinedOutput();err!=nil{t.Fatalf("HTTP %v %s",err,out)}
        t.Log("HTTPS observation",kind,stage,"verified")
    }
    for marker, want := range''')
    test.write_text(text)
    engine = (rt/"runner_linux_test.go").read_text()
    engine = engine[engine.index("type fakeEngine struct"):engine.index("func journalFor")]
    target = tr/"server_test.go"
    text = target.read_text().replace('"sync"', '"sync"\n"strings"')
    text = text.replace('dir := t.TempDir()', '''if trialConfig!=nil{s.c=*trialConfig}
    dir := t.TempDir()''', 1)
    assert 'if trialConfig!=nil' in text
    text += '''
type State = node.State
type Record = node.Record
var ErrAbsent = node.ErrAbsent
var trialConfig *node.Config
''' + engine + '''
func TestTrialObservation(t *testing.T){
 base:=os.Getenv("TRIAL_SOURCE")
 var in struct{ Config node.Config; Data []byte }
 raw,err:=os.ReadFile(filepath.Join(base,"input"))
 if err!=nil||json.Unmarshal(raw,&in)!=nil{t.Fatal("input")}
 trialConfig=&in.Config
 s:=fixture(t)
 root:=filepath.Join(t.TempDir(),"journal")
 if err=os.Mkdir(root,0700);err!=nil{t.Fatal(err)}
 src:=filepath.Join(base,"journal")
 entries,err:=os.ReadDir(src)
 if err!=nil{t.Fatal(err)}
 for _,entry:=range entries{
   b,err:=os.ReadFile(filepath.Join(src,entry.Name()))
   if err!=nil||os.WriteFile(filepath.Join(root,entry.Name()),b,0600)!=nil{t.Fatal("copy")}
 }
 j,err:=node.OpenJournal(root,in.Config)
 if err!=nil{t.Fatal(err)}
 defer j.Close()
 kind:=os.Getenv("TRIAL_KIND")
 engine:=&fakeEngine{}
 if kind=="stopped"{engine.state=State{ID:strings.Repeat("a",64),Status:"exited",StartedAt:time.Now().UTC().Format(time.RFC3339Nano)}}
 runner:=node.New(in.Config,j,engine)
 if err=runner.EnableLong(context.Background(),"");err!=nil{t.Fatal(err)}
 server:=httptest.NewUnstartedServer(Handler(s.authority,runner))
 server.TLS=s.server.TLS.Clone()
 server.StartTLS()
 defer server.Close()
 want:=503
 if kind=="receipt"||kind=="stopped"{want=200}
 for range 2{
    code,err:=call(t,s.client,server.URL,"/v1/executions/receipts",in.Data)
    if err!=nil||code!=want||engine.creates!=0||engine.starts!=0{t.Fatal("observation mismatch",code,want,err)}
 }
 if kind=="stopped"&&engine.removes!=1{t.Fatal("removal")}
}
'''
    target.write_text(text)
    w = node/"workspace/files_linux_test.go"
    w.write_text(w.read_text()+'''
func TestTrialIncompleteWorkspace(t *testing.T){
 for _,body:=range []string{"","part"}{
  s:=example()
  root:=t.TempDir()
  path:=filepath.Join(root,s.Files[0].Path)
  if os.MkdirAll(filepath.Dir(path),0700)!=nil||os.WriteFile(path,[]byte(body),0600)!=nil{t.Fatal("seed fixture")}
  if Seed(root,s)==nil||Seed(t.TempDir(),s)!=nil{t.Fatal("partial workspace reused or fresh workspace blocked")}
 }
}
''')


if sys.argv[1] == "mounts":
    mounts()
else:
    observation()
