"""NB-41 against real receipts of the product's own commit_body. Root on a disposable GitHub machine only."""
import hashlib, json, os, re, shutil, subprocess, sys
from pathlib import Path
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
here = Path(__file__).resolve().parent
sys.path[:0] = [str(here.parents[1]/p) for p in ("deploy/lan", "tools", "services/control-plane/src")]
import peer_policy_phase as phase
base = Path("/root/dir41"); state = base/"state"; bad = []
def put(p, v):
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True); p.write_bytes(v if type(v) is bytes else json.dumps(v).encode()); p.chmod(0o600)
def batch(tag):
    rows = []; commits = base/tag/"commits"; commits.mkdir(mode=0o700, parents=True)
    for n in "12345":
        raw = (tag+n).encode(); h = hashlib.sha256(raw).hexdigest()
        row = dict(nodeId="nod_"+n*26, rotationId=tag+n, proposalDigest=h, targetChannelVersion=2, nextNodeCertificateSHA256=h)
        rows.append(row); put(commits/(row["nodeId"]+".json"), dict(phase.commit_body(dict(row, **extra), raw), controlSignature="00"))
    put(base/tag/"bundle/batch.json", dict(nodes=rows)); return base/tag/"bundle", commits
# the other fields that commit_body copies out of the manifest are not looked at by NB-41
extra = {k: "x" for k in re.findall(r'manifest\["(\w+)"\]', (here.parents[1]/"deploy/lan/peer_policy_phase.py").read_text("utf-8"))}
for k in ("nodeId","rotationId","proposalDigest","targetChannelVersion","nextNodeCertificateSHA256"): extra.pop(k, None)
try: first, later = batch("first"), batch("later")
except Exception as e:  # say which field is missing instead of a bare failure
    print("FIXTURE", type(e).__name__, e, sorted(extra)); raise
put(Path("/etc/saintvision/revocations.json"), b"[]\n")
def journal(b, p): put(state/"leaf-rotation-batch.json", dict(batchDigest=hashlib.sha256((b[0]/"batch.json").read_bytes()).hexdigest(), phase=p))
def case(what, folder, bundle, good, text, st=state, name="NB-41"):
    body = re.sub(r"DIR='<[^']*>'", f"DIR='{folder}'", (here/(name+".bash")).read_text("utf-8"))
    script = (here/"NB-T0.bash").read_text("utf-8")+f"\nexport PYTHON_BIN={sys.executable} STATE={st} BUNDLE={bundle}\n"+body+"\necho LEFT=${DIR-none}\n"
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60); out = p.stdout+p.stderr
    ok = text in out and (f"LEFT={folder}" in out) == good and ("LEFT=none" in out) != good and ("중단: " in out) != good
    print("ok  " if ok else "FAIL", what, "|", [l for l in out.splitlines() if "중단" in l or "FOLDER_OK" in l][:2], flush=True)
    if not ok: bad.append(what); print(out[-900:])
empty = base/"empty"; empty.mkdir(mode=0o700)
journal(first, "finalized")
case("closed first, its commits", first[1], first[0], True, "DEPARTURE_FOLDER_OK 마감한 갱신")
case("closed, empty folder", empty, first[0], False, "전환 영수증 5개가 없습니다")
case("closed, commits of another renewal", later[1], first[0], False, "다른 갱신의 전환 영수증")
one = base/"partial"; shutil.copytree(first[1], one); next(one.iterdir()).unlink(); one.chmod(0o700)
case("closed, one receipt missing", one, first[0], False, "전환 영수증 1개가 없습니다")
case("bundle of another renewal", first[1], later[0], False, "지금 갱신의 묶음이 아닙니다")
case("folder is not there", base/"none", first[0], False, "DIR 값을 고쳐")
case("no STATE", first[1], first[0], False, "NB-T2", st="")
open_ = base/"open"; open_.mkdir(); open_.chmod(0o777)
case("others can write", open_, first[0], False, "root만 바꿀 수")
wide = base/"wide"; shutil.copytree(first[1], wide); wide.chmod(0o755)
case("0755 as the product may leave it", wide, first[0], True, "DEPARTURE_FOLDER_OK 마감한 갱신")
link = base/"link"; link.symlink_to(base/"first"); case("link on the way", link/"commits", first[0], False, "링크가 아니고")
case("no journal", first[1], first[0], False, "파일이 없습니다", st=base/"nostate")
journal(later, "finalized")
case("closed later, its commits", later[1], later[0], True, "DEPARTURE_FOLDER_OK 마감한 갱신")
case("closed later, commits of the first", first[1], later[0], False, "다른 갱신의 전환 영수증")
for p in ("staging", "staged", "switched"):
    journal(later, p); case(p+", new empty folder", empty, later[0], True, "DEPARTURE_FOLDER_OK 마감 전 갱신")
case("switched, commits of the first", first[1], later[0], False, "다른 갱신의 전환 영수증")
journal(first, "finalized")
case("old text let the empty folder through", empty, first[0], True, "DIR=", name="NB-41-old")
print("DIR41 FAILED "+str(bad) if bad else "DIR41 DONE"); sys.exit(bool(bad))
