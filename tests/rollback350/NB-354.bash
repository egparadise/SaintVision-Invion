( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look 또는 keep>'
OUT='<앞에서 쓴 NB-231의 OUT>'
[[ $STEP =~ ^(look|keep)$ && $OUT = /* ]] || { echo '중단: STEP이나 OUT을 고치세요' >&2; exit 2; }
work() { "${PYTHON_BIN:?}" -I -B - "$1" "$OUT" <<'PY'
import json, os, re, stat, subprocess, sys
from pathlib import Path
step, out = sys.argv[1], Path(sys.argv[2])
STATE, UPLOAD, KEPT = Path("/etc/saintvision/founding-server"), Path("/etc/saintvision/upload"), out / "kept-access"
KEYS = {"control-key.pem", "signer-key.pem", "signer.pub", "public"}
MADE = ["admin.dsn", "admin.dsn.before-founding", "operator.id", "requester.uuid", "requester.binding"]
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def safe(path, folder=False):
    s = path.lstat(); need(s.st_uid == 0 and (stat.S_ISDIR if folder else stat.S_ISREG)(s.st_mode) and not s.st_mode & 0o077 and (folder or s.st_nlink == 1) and path.resolve(strict=True) == path, "root만 여는 것이 아닙니다. 고치지 말고 알립니다: " + str(path)); return path
def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
def main():
    os.umask(0o077); safe(out, True)
    done = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30); need(not done.returncode, "Docker를 읽지 못했습니다")
    need(not {"saintvision-" + n for n in ("postgres", "minio", "control-plane", "worker", "observer")} & set(done.stdout.split()), "새 DB나 서버의 이름이 아직 쓰이고 있습니다. NB-353의 NEW_DATA_KEPT를 먼저 봅니다")
    word = [r.split("=", 1)[1] for r in safe(out / "server.env").read_text().splitlines() if r.startswith("POSTGRES_PASSWORD=")]
    need(len(word) == 1 and re.fullmatch("[0-9a-f]{64}", word[0]), "server.env의 모양이 다릅니다")
    moves = []
    if os.path.lexists(STATE):
        safe(STATE, True); names = {p.name for p in STATE.iterdir()}
        need("leaf-rotation.lock" not in names, "창설 잠금이 있습니다. NB-350을 먼저 봅니다")
        odd = names - KEYS - set(MADE); need(not odd, "옮길 줄 모르는 것이 있습니다. 지우지 말고 알립니다: " + ", ".join(sorted(odd)))
        moves = [STATE / n for n in MADE if n in names]
        old = next((p for p in (STATE / MADE[1], KEPT / MADE[1], STATE / MADE[0], KEPT / MADE[0]) if os.path.lexists(p)), None)
        need(not moves or old and "password=" + word[0] in safe(old).read_text().split(), "admin.dsn이 이 OUT의 DB를 가리키지 않습니다. 옮기지 않고 알립니다")
    if os.path.lexists(UPLOAD):
        need(not any(os.path.lexists(UPLOAD / n) for n in ("audit.env", "tls.env")), "저장소 관문이 이미 켜졌습니다. 옮기지 않고 알립니다")
        pair = [UPLOAD / "object-store.json", UPLOAD / "storage-account.json"]; there = [p for p in pair if os.path.lexists(p)]
        if there:
            ids = {json.loads(safe(p if os.path.lexists(p) else KEPT / p.name).read_bytes())["accessKeyId"] for p in pair}
            need(len(ids) == 1 and all(p.stat().st_mtime >= (out / "server.env").stat().st_mtime for p in there), "저장소 계정이 이번 새 저장소의 것인지 알 수 없습니다. 옮기지 않고 알립니다")
            moves += there
    for path in moves: print(" ", path)
    if step == "look": print("OLD_ACCESS_LEFT" if moves else "OLD_ACCESS_NONE", len(moves)); return
    if moves and not os.path.lexists(KEPT): KEPT.mkdir(mode=0o700); sync(out)
    for path in moves:
        raw, to, part = safe(path).read_bytes(), KEPT / path.name, KEPT / ("." + path.name + ".part")
        safe(KEPT, True)
        if os.path.lexists(part): part.unlink()
        if not os.path.lexists(to):
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
            os.link(part, to); part.unlink(); sync(KEPT)
        need(safe(to).read_bytes() == raw, "보관한 것과 내용이 다릅니다. 둘 다 그대로 두고 알립니다: " + path.name)
        path.unlink(); sync(path.parent)
    print("OLD_ACCESS_KEPT", len(moves))
try: main()
except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
}
SEEN="$(work look)"; echo "$SEEN"
[ "$STEP" = keep ] && [[ $SEEN != *'OLD_ACCESS_NONE 0' ]] || exit 0
sure '앞 설치의 DB와 저장소 접속 파일을 OUT 아래의 kept-access로 옮깁니다. 키는 옮기지 않습니다' "$(hostname)" 'S1-나를 다시 시작하려고 자리를 비움' true
work keep
)
