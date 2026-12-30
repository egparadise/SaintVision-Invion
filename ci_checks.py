"""Disposable Linux fixtures. No site paths, identities or credentials."""
import hashlib,json,os,subprocess,sys,tempfile
from pathlib import Path
if os.getenv("GITHUB_ACTIONS")!="true":raise SystemExit(2)
here=Path(__file__).resolve().parent
root=Path(tempfile.mkdtemp());os.chdir(root)
def run(*cmd,ok=True,stdin=None):
    p=subprocess.run(cmd,input=stdin,capture_output=True,text=True,timeout=150)
    if (p.returncode==0)!=ok:raise RuntimeError(str(cmd[0])+" unexpected exit "+str(p.returncode))
    return p.stdout.strip()
def write(p,obj):Path(p).write_text(json.dumps(obj))
def py(name,*a,ok=True):return run(sys.executable,str(here/name),*map(str,a),ok=ok)
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
# PostgreSQL isolates aggregates inside the database with one read-only transaction.
run("sudo","systemctl","start","postgresql")
run("sudo","-u","postgres","psql","-Xq","-v","ON_ERROR_STOP=1",stdin="""
CREATE TABLE realm(id int primary key,name text);CREATE TABLE user_entity(realm_id int);CREATE TABLE client(realm_id int);
INSERT INTO realm VALUES(1,'master'),(2,'fixture'),(3,'unlisted');
INSERT INTO user_entity VALUES(1),(2),(2);INSERT INTO client VALUES(1),(2),(2),(3);
CREATE ROLE count_reader;
GRANT SELECT(id,name) ON realm TO count_reader;
GRANT SELECT(realm_id) ON user_entity,client TO count_reader;
""")
sql=(here/"pc2-counts.sql").read_text()
pg=run("sudo","-u","postgres","psql","-XqAt","-v","app_realm=fixture","-v","idp_schema=public",stdin="SET ROLE count_reader;\n"+sql)
Path("pg").write_text(pg)
rows="COUNT master 1 1 unknown partial actual_last_change_unknown\nCOUNT fixture 3 1 unknown partial actual_last_change_unknown\nCOUNT other 0 1 unknown partial actual_last_change_unknown\n"
def compare():return py("compare_counts.py","--pg","pg","--h2","h2","--realm","fixture")
Path("h2").write_text(rows+"PLAINTEXT_REMOVAL_VERIFIED\n")
delta=[json.loads(l) for l in compare().splitlines()]
assert next(r for r in delta if r["bucket"]=="app")["pc3_minus_pc2"]==[1,-1]
Path("h2").write_text(rows);py("compare_counts.py","--pg","pg","--h2","h2","--realm","fixture",ok=False)
print("POSTGRES_COUNTS_DIFFERENCES_AND_CLEANUP_GATE_PASS",flush=True)
# Actual compose recreation; unrelated sentinel, image, project and bundle pinned.
run("docker","pull","python:3.12-alpine")
(root/"old").mkdir();(root/"new").mkdir()
for side in ("old","new"):(root/side/"keys.json").write_bytes(b'{"keys":[]}')
(root/"env").touch()
server="""from http.server import BaseHTTPRequestHandler,HTTPServer
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  ok=self.path=='/readyz' or self.path=='/private' and self.headers.get('Authorization')=='Bearer fixture'
  self.send_response(200 if ok else 401);self.end_headers();self.wfile.write(b'{"ok":true}')
 def log_message(self,*args):pass
HTTPServer(('0.0.0.0',8080),H).serve_forever()
"""
for side in ("old","new"):
    file= side=="old"
    src=root/side/"keys.json" if file else root/side
    target="/etc/old.json" if file else "/run/fixture"
    compose={"services":{"api":{"image":"python:3.12-alpine","command":["python","-c",server],"ports":["127.0.0.1:18081:8080"],"volumes":[dict(type="bind",source=str(src),target=target,read_only=True)]},"sentinel":{"image":"python:3.12-alpine","command":["sleep","900"]}}}
    clientconfig=root/(side+"-settings.json")
    write(clientconfig,{"stable":True,"auth":{"jwks":target if file else target+"/keys.json"}})
    compose["services"]["api"]["volumes"].append(dict(type="bind",target="/fixture-settings.json",source=str(clientconfig),read_only=True))
    write(side+".json",compose)
base=["docker","compose","--project-directory",str(root),"-p","fieldtrial","-f",str(root/"old.json")]
run(*base,"up","-d")
sentinel=run(*base,"ps","-q","sentinel")
config=dict(directory=str(root),project="fieldtrial",env_file=str(root/"env"),service="api",image_id=run("docker","image","inspect","-f","{{.Id}}","python:3.12-alpine"),bundle_sha256=sha(root/"old/keys.json"),lock=str(root/"lock"),startup_seconds=2)
for side,target in (("old","/etc/old.json"),("new","/run/fixture")):
    probe=dict(ready="http://127.0.0.1:18081/readyz",protected="http://127.0.0.1:18081/private",api_origin="http://127.0.0.1:18081",
               approved_token_command=[sys.executable,"-c","import sys,pathlib;sys.exit(1) if pathlib.Path(sys.argv[1]).exists() else print('fixture')",str(root/("fail-"+side))],
               public_bundle=str(root/side/"keys.json"),json_path=["ok"],expected=True)
    probe_config=root/(side+"-probe.json")
    write(probe_config,probe)
    config[side]=dict(compose=str(root/(side+".json")),source=str(root/side/"keys.json" if side=="old" else root/side),target=target,bundle=target if side=="old" else target+"/keys.json",probe=[sys.executable,str(here/"api_probe.py"),str(probe_config),side])
    clientconfig=root/(side+"-settings.json")
    config[side]["config_bind"]=dict(source=str(clientconfig),target="/fixture-settings.json",sha256=sha(clientconfig),json_path=["auth","jwks"])
write("api.json",config)
config["plans"]=json.loads(py("api_switch.py","plan","api.json"));write("api.json",config)
def switch(mode,ok=True):return py("api_switch.py",mode,"api.json","--approved-config-sha256",sha("api.json"),ok=ok)
switch("forward");switch("verify-new");switch("reverse");switch("verify-old")
(root/"fail-new").touch();switch("forward",False);switch("verify-old")
assert run(*base,"ps","-q","sentinel")==sentinel
old=json.loads(Path("new.json").read_text());old["services"]["api"]["privileged"]=True;write("new.json",old)
py("api_switch.py","plan","api.json",ok=False)
print("COMPOSE_SINGLE_SERVICE_FORWARD_REVERSE_ROLLBACK_DRIFT_PASS",flush=True)
# Witness stage ordering and failed probe.
stages=["S","A","B","T0","L","abort","target-fenced","source-up","login"]
c=dict(generation="fixture",probe_seconds=5,probes={stage:[sys.executable,"-c","import sys;print(sys.argv[1])",json.dumps(dict(stage=stage,generation="fixture",verified=True))] for stage in stages})
write("clock.json",c)
def clock(route,stage,ok=True):return py("rehearsal_clock.py","clock.json","ledger",route,stage,sha("clock.json"),ok=ok)
clock("forward","B",False)
for s in stages[:5]:clock("forward",s)
for s in stages[5:]:clock("return",s)
clock("return","login",False)
assert json.loads(Path("ledger").read_text().splitlines()[-1])["elapsed_seconds"]>0
print("SINGLE_CLOCK_FOUR_INTERVALS_AND_RETURN_PASS",flush=True)


Path("hosts").write_text("127.0.0.1 localhost\n")
py("hosts_candidate.py","hosts","candidate","fixture.example.invalid","127.0.0.2","absent",sha("hosts"))
assert "127.0.0.2" in Path("candidate").read_text() and "fixture" not in Path("hosts").read_text()
Path("hosts").write_text("127.0.0.3 fixture.example.invalid alias\n")
py("hosts_candidate.py","hosts","another","fixture.example.invalid","127.0.0.2","127.0.0.3",sha("hosts"),ok=False)
