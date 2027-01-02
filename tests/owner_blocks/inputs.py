"""Run both preparation pastes on a disposable runner with synthetic restore records."""
from linux import *
os.environ["REPO"]="/opt/saintvision/repo"
root=Path("/etc/saintvision")
trust=root/"node-transition-approval"
trust.mkdir(exist_ok=True,parents=True)
public=root/"founding-public"
public.mkdir()
base=Path("/root/trial-evidence")
base.mkdir()
out=root/"founding-evidence"
def write(p,b):
    p.write_bytes(b)
    return sha(b)
image=run("docker","image","inspect","-f","{{.Id}}","probe-server:trial")
pin=run("docker","run","--rm","--network","none","--entrypoint","sha256sum",image,"/usr/local/bin/python3").split()[0]
ip=run("hostname","-I").split()[0]
args=dict(STEP="server",CP_ID=image,CP_SHA=pin,CP_IP=ip)
block("195",dict(args,CP_SHA="0"*64),bad=True)
exe=trust/"executables"
assert sha((exe/"cp").read_bytes())==pin and not (root/"founding-server").exists()
exe.rename(base/"refused")
block("195",args,"FOUNDING_INPUT_OK server")
cp=root/"founding-server/public/CP.json"
saved=cp.read_bytes()
assert json.loads(saved)["executable"]==pin
block("195",args,bad=True)
assert cp.read_bytes()==saved
print("SERVER_REPEAT_REFUSED",flush=True)
timepoint=dt.datetime.now(dt.timezone.utc).isoformat()
archive=b"PGDMP"+secrets.token_bytes(512)
archive_hash=write(base/"snapshot.dump",archive)
common=dict(archiveSha256=archive_hash,archiveBytes=len(archive))
manifest=put(base/"manifest.json",dict(common,scope="local-pilot-database-snapshot",sourceInventory=["fixture"],sourceHeads=["fixture"],createdAt=timepoint,tenantId=str(uuid.uuid4()),recoveryEpoch=str(uuid.uuid4())))
checks="independentClusterRestore securitySchemaMatched restoreExactRows oldColumnRowsPreserved replayExactRows permissionGroupsSafe runtimeTransactionPassed sourceBackupUnchanged disposableClusterRemoved".split()
receipt=put(base/"result.json",dict(common,scope="independent-disposable-cluster-retained-backup-restore",status="passed",finalHeads=["fixture"],differentTenantNodesVisible=0,cleanup=dict(status="confirmed-removed"),startedAt=timepoint,completedAt=timepoint,**dict.fromkeys(checks,True)))
put(base/"witness.json",dict(backup=str(base),manifest=manifest,archive=archive_hash,result=receipt))
args=dict(STEP="evidence",SEARCH=base/"report",RESTORE=base,LEGACY_DIR=base,NODE_EXE=base/"node",LOGIN_CA=base/"login")
args["SEARCH_SHA"]=write(args["SEARCH"],b"synthetic search")
for key,name in [("CA","ca.pem"),("DEV","devices.pem"),("SIGN","signer.pub"),("NODE","node"),("LOGIN","login")]:
    args[key+"_SHA"]=write(base/name,secrets.token_bytes(32))
for i in range(1,6):
    put(public/f"node{i}.json",dict(executable=args["NODE_SHA"]))
block("195",dict(args,SEARCH_SHA="0"*64),bad=True)
assert not out.exists() and not (public/"old-chain.pem").exists()
block("195",args,"FOUNDING_INPUT_OK evidence")
assert json.loads((out/"backup.json").read_bytes())["archiveSha256"]==archive_hash
def digest_set():
    return {p:sha(p.read_bytes()) for folder in (out,public,exe) for p in folder.iterdir()}
saved=digest_set()
block("195",args,bad=True)
assert saved==digest_set()
ok("195")
