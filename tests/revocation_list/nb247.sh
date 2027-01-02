( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 다시 붙입니다' >&2; exit 2; }
REVOKED_NODE='<NB-42에서 회수한 노드 ID>'
[[ $REVOKED_NODE =~ ^nod_[0-9A-HJKMNP-TV-Z]{26}$ ]] || { echo '중단: 노드 ID의 형식이 다릅니다' >&2; exit 2; }
files "${REG:?NB-246과 NB-41을 먼저 합니다}"
"${PYTHON_BIN:?}" -I - "${STATE:?}" "${BUNDLE:?}" "$REG" "$REVOKED_NODE" <<'PY' || { echo '중단: 목록에 들어갔는지 확인하지 못했습니다. NB-44로 넘어가지 말고, 까닭을 고친 뒤 같은 노드와 묶음으로 이 블록을 다시 붙입니다' >&2; exit 3; }
import fcntl, hashlib, json, os, re, stat, sys, tempfile
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes
def need(ok, why):
    if not ok: raise SystemExit(why)
state, bundle, reg, node = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
home = reg.parent
need(home.resolve() == home and home.stat().st_uid == 0 and not home.stat().st_mode & 0o022, "목록의 폴더는 root만 바꿀 수 있어야 합니다")
lock = os.open(home, os.O_RDONLY | os.O_DIRECTORY); fcntl.flock(lock, fcntl.LOCK_EX)
info = reg.lstat()
need(stat.S_ISREG(info.st_mode) and reg.resolve() == reg and info.st_uid == 0 and info.st_mode & 0o7777 == 0o600 and info.st_nlink == 1, "목록은 root 소유 0600의 보통 파일이어야 합니다")
found = [n for n in json.loads((state / "private-state.json").read_bytes())["nodes"] if n["nodeId"] == node]
need(len(found) == 1 and found[0].get("credentialRevoked") is True, "아직 회수하지 않은 노드입니다. NB-42를 먼저 합니다")
reason, when = found[0].get("credentialRevocationReason"), found[0].get("credentialRevokedAt")
need(type(reason) is str and reason and type(when) is str and when, "회수 기록에 사유나 시각이 없습니다")
journal = json.loads((state / "leaf-rotation-batch.json").read_bytes()); raw = (bundle / "batch.json").read_bytes()
need(hashlib.sha256(raw).hexdigest() == journal["batchDigest"], "이번 갱신의 묶음이 아닙니다. BUNDLE을 고칩니다")
spec = [n for n in json.loads(raw)["nodes"] if n["nodeId"] == node]
need(len(spec) == 1, "이번 묶음에 없는 노드입니다")
# 옛 인증서의 지문은 묶음 목록이 아니라 그 노드의 갱신 안에 있다. 목록이 적은 해시로 갱신 안부터 확인한다
text = (bundle / "nodes" / node / "rotation.json").read_bytes()
need(hashlib.sha256(text).hexdigest() == spec[0]["proposalDigest"], "이 노드의 갱신 안이 묶음 목록과 다릅니다")
plan = json.loads(text)
need(plan["nodeId"] == node and plan["nextNodeCertificateSHA256"] == spec[0]["nextNodeCertificateSHA256"], "갱신 안의 노드나 새 인증서가 묶음 목록과 다릅니다")
add = []
for name, key in (("previous-node-cert.pem", "currentNodeCertificateSHA256"), ("node-cert.pem", "nextNodeCertificateSHA256")):
    cert = x509.load_pem_x509_certificate((bundle / "nodes" / node / name).read_bytes())
    pin = cert.fingerprint(hashes.SHA256()).hex()
    need(pin == plan[key], "묶음의 인증서가 갱신 안과 다릅니다")
    add.append(dict(certificateSHA256=pin, serialNumber=str(cert.serial_number), reason=reason, revokedAt=when))
before = reg.read_bytes(); rows = json.loads(before)
need(type(rows) is list and all(type(r) is dict and re.fullmatch("[a-f0-9]{64}", str(r.get("certificateSHA256", "")))
     and all(type(r.get(k)) is str for k in ("serialNumber", "reason", "revokedAt")) for r in rows), "목록이 손상됐습니다")
for row in add:
    same = [r for r in rows if r["certificateSHA256"] == row["certificateSHA256"]]
    need(same in ([], [row]), "이 인증서의 줄이 이미 다르게 적혀 있습니다")
    if not same: rows.append(row)
after = (json.dumps(rows, sort_keys=True, separators=(",", ":")) + "\n").encode()
if json.loads(before) != rows:
    fd, temp = tempfile.mkstemp(prefix=".revocations.", dir=home)
    try:
        with os.fdopen(fd, "wb") as out: out.write(after); out.flush(); os.fsync(out.fileno())
        os.replace(temp, reg)
    except BaseException:
        os.unlink(temp); raise
    os.fsync(lock)
done = json.loads(reg.read_bytes())
need(done == rows and reg.lstat().st_mode & 0o7777 == 0o600, "쓴 목록을 다시 읽으니 다릅니다")
print("REVOCATIONS_ADDED", node, len(done), hashlib.sha256(reg.read_bytes()).hexdigest())
PY
)
