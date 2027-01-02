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
def doc(b, kind, node="nod_"+"3"*26): return dict(purpose=f"saintvision/renewal-revoked-{kind}/v1", batchSHA256=hashlib.sha256((b[0]/"batch.json").read_bytes()).hexdigest(), removedNodeId=node)
def made(name, files, mode=0o700):
    p = base/name; p.mkdir(mode=0o700)
    for n, v in files.items(): put(p/n, v)
    p.chmod(mode); return p
receipts = lambda b: {p.name: p.read_bytes() for p in b[1].iterdir()}
fresh_wide = made("fresh-wide", {}, 0o755); fresh_group = made("fresh-group", {}, 0o750); foreign = made("foreign", {"notes.txt": b"x"}); hidden = made("hidden", {".x": b"x"})
mine = made("mine", {"approval.json": doc(later, "install")}); both = made("both", {"approval.json": doc(later, "switched"), "signatures.json": {}})
for p in ("prepared", "staging", "staged", "switched"):
    journal(later, p); case(p+", new empty folder", empty, later[0], True, "DEPARTURE_FOLDER_OK 마감 전 갱신, 빈 새 폴더")
    case(p+", empty but 0755", fresh_wide, later[0], False, "0700 폴더를"); case(p+", empty but 0750", fresh_group, later[0], False, "0700 폴더를")
    case(p+", only another file", foreign, later[0], False, "다른 것이 있습니다: notes.txt"); case(p+", hidden file", hidden, later[0], False, "다른 것이 있습니다: .x")
    case(p+", the departure already begun", mine, later[0], True, "하던 이탈의 폴더"); case(p+", with signatures", both, later[0], True, "하던 이탈의 폴더")
case("begun, folder opened to 0755", made("mine-wide", {"approval.json": doc(later, "install")}, 0o755), later[0], False, "0700 폴더를")
case("begun in another renewal", made("other", {"approval.json": doc(first, "install")}), later[0], False, "다른 갱신의 이탈 원문")
case("begun, unknown purpose", made("odd", {"approval.json": dict(doc(later, "install"), purpose="saintvision/other/v1")}), later[0], False, "다른 갱신의 이탈 원문")
case("begun, a node that is not there", made("who", {"approval.json": doc(later, "install", "nod_x")}), later[0], False, "다른 갱신의 이탈 원문")
case("begun, broken document", made("broken", {"approval.json": b"{"}), later[0], False, "읽지 못했습니다")
case("signatures without a document", made("loose", {"signatures.json": {}}), later[0], False, "다른 것이 있습니다: signatures.json")
case("begun, and something else", made("plus", {"approval.json": doc(later, "install"), "notes.txt": b"x"}), later[0], False, "다른 것이 있습니다: notes.txt")
case("switched, commits of the first", first[1], later[0], False, "다른 갱신의 전환 영수증")
later[1].chmod(0o700); case("switched, own receipts but no departure", later[1], later[0], False, "다른 것이 있습니다: nod_")
case("switched, applied: five receipts beside the document", made("applied", {"approval.json": doc(later, "switched"), **receipts(later)}), later[0], True, "하던 이탈의 폴더")
case("switched, cut while the receipts were written", made("cut", {"approval.json": doc(later, "switched"), **dict(list(receipts(later).items())[:2]), "tmpab12cd_x": b"half"}), later[0], True, "하던 이탈의 폴더")
case("install kind never leaves receipts", made("kinds", {"approval.json": doc(later, "install"), **receipts(later)}), later[0], False, "다른 것이 있습니다: nod_")
for p in ("aborted", "", None, 1): journal(later, p); case(f"unknown phase {p!r}", empty, later[0], False, "갱신 단계를 알 수 없습니다")
one_name = sorted(receipts(later))[0]
def claims(value): return {**receipts(later), one_name: dict(json.loads(receipts(later)[one_name]), committed=value)}
for p, extra_file in (("finalized", {}), ("switched", {"approval.json": doc(later, "switched")})):
    journal(later, p)
    for v in (1, "true", False, None): case(f"{p}, committed {v!r}", made(f"claim-{p}-{v}", {**claims(v), **extra_file}), later[0], False, "다른 갱신의 전환 영수증")
journal(later, "finalized")
case("closed by four, its departure folder", mine, later[0], True, "DEPARTURE_FOLDER_OK 이탈과 함께 마감한 갱신")
case("closed, receipts with the document of this departure", base/"applied", later[0], True, "DEPARTURE_FOLDER_OK 마감한 갱신")
case("closed, document of another renewal", base/"other", later[0], False, "다른 갱신의 이탈 원문")
case("closed, an abort does not stand for receipts", made("abort", {"approval.json": doc(later, "abort")}), later[0], False, "전환 영수증 5개가 없습니다")
journal(first, "finalized")
case("old text let the empty folder through", empty, first[0], True, "DIR=", name="NB-41-old")

# ---- NB-45b. STAND-INS: the product's apply only answers, and the real note tool (checked by its hash) is not run but counted
NORMAL = base/"normal"; put(NORMAL/"tools/lan_pilot.py", b'print(\'{"applied": true}\')\n'); calls = base/"calls"
tool = Path("/opt/saintvision/repo/fieldtrial/departure_note.py"); tool.parent.mkdir(parents=True, exist_ok=True); tool.write_bytes((here/"departure_note.py").read_bytes())
py = base/"python"; py.write_text(f"""#!/bin/bash
case " $* " in *" {tool} "*) echo "$*" >> {calls}; echo "DEPARTURE_NOTED stand-in"; exit 0;; esac
exec {sys.executable} "$@"
"""); py.chmod(0o755)
def apply(what, folder, code, text, noted, name="NB-45b", before=None, also=()):
    calls.unlink(missing_ok=True)
    body = (here/(name+".bash")).read_text("utf-8"); body = body.replace("EXTRA=('<NB-45a와 같게>')", "EXTRA=()").replace("'<NB-45a가 준 confirm>'", "0"*64); assert "<NB" not in body
    script = base/"paste.bash"; script.write_text((here/"NB-T0.bash").read_text("utf-8")+f"\nexport PYTHON_BIN={py} STATE={state} BUNDLE={later[0]} NORMAL={NORMAL} DIR={folder} REG=/etc/saintvision/revocations.json; LIVE=(--stand-in)\n"+body)
    p = subprocess.run(["script", "-qefc", f"bash {script}", "/dev/null"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60); out = p.stdout.replace("\r", "")
    done = calls.exists(); ok = '"applied": true' in out and p.returncode == code and f"종료 코드 {code}" in out and text in out and done == noted and (("DEPARTURE_CLOSED" in out) == (text == "DEPARTURE_CLOSED")) and (("DEPARTURE_ABORTED" in out) == (text == "DEPARTURE_ABORTED"))
    print("ok  " if ok else "FAIL", "45b", what, "| exit", p.returncode, "| note written", done, flush=True)
    if not ok: bad.append("45b "+what); print(out[-1200:])
for p in ("prepared", "staging", "staged", "switched"):
    journal(later, p); apply(p, mine, 0, "DEPARTURE_NOTED", True)
journal(later, "finalized"); apply("closed", base/"applied", 0, "DEPARTURE_CLOSED", False); apply("closed, pasted again", base/"applied", 0, "DEPARTURE_CLOSED", False)
# an abort: STAND-IN for the closing, in the product's format and signed with a key made here. first = the closed renewal before, later = the one given up
import datetime
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
canon = lambda v: (json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))+"\n").encode()
digest = lambda raw: hashlib.sha256(raw).hexdigest()
key, name, day = Ed25519PrivateKey.generate(), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trial")]), datetime.datetime.now(datetime.timezone.utc)
put(state/"control-cert.pem", x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(day-datetime.timedelta(1)).not_valid_after(day+datetime.timedelta(1)).sign(key, None).public_bytes(serialization.Encoding.PEM))
for b, n in ((first, "one"), (later, "two")): put(b[0]/"batch.json", dict(json.loads((b[0]/"batch.json").read_bytes()), batchId=n))
where, done = state/"leaf-rotation-batch.json", state/"leaf-rotation-finalized"; shaof = lambda b: digest((b[0]/"batch.json").read_bytes())
ended = canon(dict(phase="finalized", batchDigest=shaof(first), bundlePath=str(first[0]), note="before"))
put(done/"one.json", before := canon(dict(terminalJournalRaw=ended.decode())))
gone = made("gone", {"approval.json": canon(doc(later, "abort"))})
def closing(**change): return dict(dict(schemaVersion="saintvision-lan-revoked-abort:1", batchManifest=(later[0]/"batch.json").read_text(), departureApprovalSHA256=digest((gone/"approval.json").read_bytes()), previousArchiveSHA256=digest(before), terminalJournalRaw=ended.decode()), **change)
def sealed(body, by=key): return canon(dict(body, controlSignature=by.sign(canon(body)).hex()))
def reset(): put(where, ended); put(done/"two.json", sealed(closing())); put(done/"one.json", before)
NO = "아무것도 기록하지 않았습니다"
reset(); apply("abort, the journal before is back", gone, 0, "DEPARTURE_ABORTED", False)
for what, now in (("still at the given-up renewal", canon(dict(phase="prepared", batchDigest=shaof(later), bundlePath=str(later[0])))), ("the given-up renewal called closed", canon(dict(phase="finalized", batchDigest=shaof(later), bundlePath=str(later[0])))),
                  ("back but not closed", ended.replace(b"finalized", b"switched")), ("back with one other field", ended.replace(b"before", b"behind")), ("broken", b"{"), ("empty", b"")):
    reset(); put(where, now); apply("abort, journal "+what, gone, 2, NO, False)
for what, text in (("signed by another key", sealed(closing(), Ed25519PrivateKey.generate())), ("changed after signing", sealed(closing()).replace(b"abort:1", b"abort:2")), ("of another kind", sealed(closing(schemaVersion="saintvision-lan-revoked-batch:1"))),
                   ("of another approval", sealed(closing(departureApprovalSHA256="0"*64))), ("of another renewal", sealed(closing(batchManifest=(first[0]/"batch.json").read_text()))), ("naming another predecessor", sealed(closing(previousArchiveSHA256="0"*64))),
                   ("with another journal", sealed(closing(terminalJournalRaw="{}"))), ("without a signature", canon(closing()))):
    reset(); put(done/"two.json", text); apply("abort, closing "+what, gone, 2, NO, False)
reset(); (done/"two.json").unlink(); apply("abort, no closing", gone, 2, NO, False)
reset(); (done/"one.json").unlink(); apply("abort, no archive before", gone, 2, NO, False)
reset(); where.unlink(); apply("abort, no journal", gone, 2, NO, False)
reset(); put(done/"one.json", canon(dict(terminalJournalRaw="{}"))); apply("abort, another archive before", gone, 2, NO, False)
reset(); apply("the text before this one took an unfinished abort", (put(where, b"{}"), put(where, canon(dict(phase="prepared", batchDigest=shaof(later)))), gone)[2], 0, "미설치 중단", False, name="NB-45b-old")
for b, k, n in ((later, "install", "mine"), (later, "switched", "applied"), (later, "install", "odd")): put(base/n/"approval.json", dict(doc(b, k), **({"purpose": "saintvision/other/v1"} if n == "odd" else {})))
put(base/"other/approval.json", doc(first, "install"))
journal(later, "staging"); nothing = made("nothing", {}); isdir = made("isdir", {}); (isdir/"approval.json").mkdir()
apply("no document", nothing, 2, NO, False); apply("document cannot be read", isdir, 2, NO, False); apply("broken document", base/"broken", 2, NO, False); apply("unknown purpose", base/"odd", 2, NO, False); apply("document of another renewal", base/"other", 2, NO, False)
for v in ("aborted", None): journal(later, v); apply(f"unknown phase {v!r}", mine, 2, NO, False)
at = state/"leaf-rotation-batch.json"; at.write_bytes(b"{"); apply("broken journal", mine, 2, NO, False)
at.write_bytes(b"{}"); apply("journal without a phase", mine, 2, NO, False)
at.unlink(); apply("no journal", mine, 2, NO, False); at.mkdir(); apply("journal cannot be read", mine, 2, NO, False)
apply("the text before this one went on to the note", mine, 0, "DEPARTURE_NOTED", True, name="NB-45b-old"); at.rmdir()
journal(later, "staging"); tool.write_bytes(b"other"); apply("another note tool", mine, 1, "", False)
print("DIR41 FAILED "+str(bad) if bad else "DIR41 DONE"); sys.exit(bool(bad))
