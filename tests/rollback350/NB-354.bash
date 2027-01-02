( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look 또는 keep>'
OUT='<앞에서 쓴 NB-231의 OUT>'
REQUESTER='<NB-318의 REQUESTER_BOUND에서 적은 해시 64자. NB-318을 하지 않았으면 none>'
[[ $STEP =~ ^(look|keep)$ && $OUT = /* && $REQUESTER =~ ^(none|[0-9a-f]{64})$ ]] || { echo '중단: STEP, OUT, REQUESTER를 고치세요' >&2; exit 2; }
work() { "${PYTHON_BIN:?}" -I -B - "$1" "$OUT" "$REQUESTER" "$2" <<'PY'
import ctypes, hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path
step, out, requester, pinned = sys.argv[1], Path(sys.argv[2]), *sys.argv[3:]
STATE, UPLOAD, KEPT = Path("/etc/saintvision/founding-server"), Path("/etc/saintvision/upload"), out / "kept-access"
KEYS = {"control-key.pem", "signer-key.pem", "signer.pub", "public"}
WHO, STORE = ["operator.id", "requester.uuid", "requester.binding"], ["object-store.json", "storage-account.json"]
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def digest(raw): return hashlib.sha256(raw).hexdigest()
def docker(*args):
    done = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    need(not done.returncode, "Docker를 읽지 못했습니다"); return done.stdout
def safe(path, folder=False):
    s = path.lstat(); need(s.st_uid == 0 and (stat.S_ISDIR if folder else stat.S_ISREG)(s.st_mode) and not s.st_mode & 0o077 and (folder or s.st_nlink == 1) and path.resolve(strict=True) == path, "root만 여는 것이 아닙니다. 고치지 말고 알립니다: " + str(path)); return path
def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)
def place(part, to): # 이미 있으면 덮지 않고 실패함
    if ctypes.CDLL(None, use_errno=True).renameat2(-100, os.fsencode(part), -100, os.fsencode(to), 1): raise OSError(ctypes.get_errno(), "renameat2")
def find(home, names):
    """Each original, or the copy an earlier cut run already kept."""
    there = [home / n for n in names if os.path.lexists(home / n)]
    if not there: return [], {}
    need(all(os.path.lexists(home / n) or os.path.lexists(KEPT / n) for n in names), "함께 있어야 할 파일이 모자랍니다. 옮기지 않고 알립니다: " + ", ".join(names))
    return there, {n: safe(home / n if os.path.lexists(home / n) else KEPT / n).read_bytes() for n in names}
def survey():
    rows = safe(out / "server.env").read_text().splitlines()
    def field(key):
        got = [r[len(key) + 1:] for r in rows if r.startswith(key + "=")]; need(len(got) == 1 and got[0], "server.env에서 값을 읽지 못했습니다: " + key); return got[0]
    moves = []
    if os.path.lexists(KEPT):
        odd = {p.name for p in safe(KEPT, True).iterdir()} - {x for n in ["admin.dsn", *WHO, *STORE] for x in (n, "." + n + ".part")}; need(not odd, "kept-access에 모르는 것이 있습니다. 지우지 말고 알립니다: " + ", ".join(sorted(odd)))
    if os.path.lexists(STATE):
        names = {p.name for p in safe(STATE, True).iterdir()}
        need("leaf-rotation.lock" not in names, "창설 잠금이 있습니다. NB-350을 먼저 봅니다")
        odd = names - KEYS - {"admin.dsn", *WHO}; need(not odd, "옮길 줄 모르는 것이 있습니다. 지우지 말고 알립니다: " + ", ".join(sorted(odd)))
        there, text = find(STATE, ["admin.dsn"]); word = field("POSTGRES_PASSWORD"); need(re.fullmatch("[0-9a-f]{64}", word), "server.env의 모양이 다릅니다")
        need(not there or text["admin.dsn"] == f"host=127.0.0.1 port=5432 dbname=saintvision user=postgres password={word}\n".encode(), "admin.dsn이 NB-256이 이 OUT으로 만든 것과 다릅니다. 옮기지 않고 알립니다"); moves += there
        there, text = find(STATE, WHO)
        if there:
            need(digest(text["requester.binding"]) == requester, "요청자 파일이 적은 REQUESTER_BOUND의 것이 아닙니다. 옮기지 않고 알립니다")
            user, person, _, _ = json.loads(text["requester.binding"]); need(text["operator.id"] == (user + "\n").encode() and text["requester.uuid"] == (person + "\n").encode(), "요청자 파일 세 개가 서로 맞지 않습니다. 옮기지 않고 알립니다"); moves += there
    if os.path.lexists(UPLOAD):
        need(not any(os.path.lexists(UPLOAD / n) for n in ("audit.env", "tls.env")), "저장소 관문이 이미 켜졌습니다. 옮기지 않고 알립니다")
        there, text = find(UPLOAD, STORE)
        if there:
            key, note = (json.loads(text[n]) for n in STORE); who, word = key["accessKeyId"], key["secretAccessKey"]
            need(re.fullmatch("[0-9a-f]{20}", who) and re.fullmatch("[0-9a-f]{40}", word) and note["accessKeyId"] == who, "저장소 계정 파일 두 개가 서로 맞지 않습니다. 옮기지 않고 알립니다")
            disk, = json.loads(docker("volume", "inspect", field("INV_MINIO_VOLUME"))); mark = digest(f"{field('INV_RELEASE_COMPOSE_PROJECT')} {field('INV_RECOVERY_EPOCH')} {out}".encode())[:40]
            need((disk["Labels"] or {}).get("saintvision.new-data") == mark, "이번 설치가 만든 저장소 볼륨이 아닙니다. 옮기지 않고 알립니다")
            held = Path(disk["Mountpoint"], ".minio.sys/config/iam/users", who, "identity.json/xl.meta"); raw = held.read_bytes() if held.is_file() and not held.is_symlink() else b""
            need(who.encode() in raw and word.encode() in raw, "앞 새 저장소의 볼륨에 이 계정과 암호가 없습니다. 옮기지 않고 알립니다"); moves += there
    seen = {p: safe(p).read_bytes() for p in moves}
    for p, raw in seen.items():
        to, part = KEPT / p.name, KEPT / ("." + p.name + ".part")
        need(not os.path.lexists(to) or safe(to).read_bytes() == raw, "보관한 것과 내용이 다릅니다. 둘 다 그대로 두고 알립니다: " + p.name)
        need(not os.path.lexists(part) or raw.startswith(safe(part).read_bytes()), "쓰다 만 보관본의 내용이 다릅니다. 지우지 말고 알립니다: " + str(part))
    return seen
def main():
    os.umask(0o077); safe(out, True)
    need(not {"saintvision-" + n for n in ("postgres", "minio", "control-plane", "worker", "observer")} & set(docker("ps", "-a", "--format", "{{.Names}}").split()), "새 DB나 서버의 이름이 아직 쓰이고 있습니다. NB-353의 NEW_DATA_KEPT를 먼저 봅니다")
    seen = survey(); pin = digest("".join(f"{p} {digest(raw)}\n" for p, raw in seen.items()).encode())
    if step == "look":
        for p in seen: print(" ", p)
        print("OLD_ACCESS_LEFT" if seen else "OLD_ACCESS_NONE", len(seen), pin); return
    need(pin == pinned, "답하는 동안 파일이 바뀌었습니다. 아무것도 옮기지 않았습니다. look부터 다시 합니다")
    if not os.path.lexists(KEPT): KEPT.mkdir(mode=0o700); sync(out)
    for p, raw in seen.items():
        to, part = safe(KEPT, True) / p.name, KEPT / ("." + p.name + ".part")
        if os.path.lexists(part): need(raw.startswith(safe(part).read_bytes()), "쓰다 만 보관본의 내용이 다릅니다. 지우지 말고 알립니다: " + str(part)); part.unlink()
        if not os.path.lexists(to):
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
            place(part, to)
        sync(safe(to)); sync(KEPT)
        need(safe(to).read_bytes() == raw == safe(p).read_bytes(), "보관한 것과 원래 것이 다릅니다. 둘 다 그대로 두고 알립니다: " + p.name)
        p.unlink(); sync(p.parent)
    print("OLD_ACCESS_KEPT", len(seen))
try: main()
except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽거나 쓰지 못했습니다 (" + type(error).__name__ + "). 지우지 말고 look부터 다시 봅니다") from None
PY
}
SEEN="$(work look none)"; echo "$SEEN"; PIN="${SEEN##* }"
[ "$STEP" = keep ] && [[ $SEEN != *'OLD_ACCESS_NONE 0'* ]] || exit 0
sure '앞 설치의 DB와 저장소 접속 파일을 OUT 아래의 kept-access로 옮깁니다. 키는 옮기지 않습니다' "$(hostname)" 'S1-나를 다시 시작하려고 자리를 비움' true
work keep "$PIN"
)
