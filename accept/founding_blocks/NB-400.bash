( start || exit
STEP='<make, add, check 중 하나>'
SRC='<add면 넣을 파일의 절대 경로. 나머지는 none>'
NAME='<add면 장별 표의 이름. 나머지는 none>'
filled "$STEP" "$SRC" "$NAME"
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
case "$STEP" in make|check) [[ $SRC:$NAME = none:none ]];; add) [[ $NAME =~ ^D[1-9]-[a-z0-9][a-z0-9.-]{2,80}$ ]] && files "$SRC";; *) false;; esac || { echo '중단: STEP에 맞는 칸만 적습니다' >&2; exit 2; }
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$STEP" "$SRC" "$NAME" <<'PY'
import hashlib, os, re, stat, sys
from pathlib import Path
step, src, name = sys.argv[1:]
HOME = Path("/root/SaintVision-Private-Evidence-825de23c"); LIST = HOME / "SHA256SUMS"
SECRET = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY|AGE-SECRET-KEY-1|eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.|://[^\s:/@]+:[^\s/@]+@|(?i:[\"']?\b(?:password|passwd|client_secret|access_token|refresh_token|id_token)[\"']?\s*[:=]\s*[\"']?[^\s\"',}]{8,})")
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def sync(p):
    fd = os.open(p, os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)
def write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    sync(path.parent)
def look():
    """Every file here with its hash, and the list. Only root, nobody else, no link."""
    for up in (Path("/"), Path("/root")):
        s = up.lstat(); need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "위의 폴더를 다른 계정이 바꿀 수 있습니다: " + str(up))
    need(os.path.lexists(HOME), "폴더가 없습니다. STEP=make를 먼저 합니다"); have = {}
    for p in [HOME, *sorted(HOME.rglob("*"))]:
        s = p.lstat(); need(s.st_uid == 0 and (s.st_mode == 0o40700 or s.st_mode == 0o100600 and s.st_nlink == 1), "주인이나 권한이 다르거나 링크입니다: " + str(p))
        if stat.S_ISREG(s.st_mode) and p != LIST: have[p.relative_to(HOME).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    need(LIST.exists(), "SHA256SUMS가 없습니다. 새로 만들지 말고 알립니다")
    rows = [re.fullmatch(r"([0-9a-f]{64})  (\S+)", r) for r in LIST.read_text().splitlines()]; need(all(rows), "SHA256SUMS의 모양이 다릅니다")
    want = {r[2]: r[1] for r in rows}; need(len(want) == len(rows), "SHA256SUMS에 같은 이름이 두 번 있습니다"); return have, want
def same(have, want):
    bad = sorted(n for n in {*have, *want} if have.get(n) != want.get(n)); need(not bad, "목록과 다른 파일이 있습니다. 지우거나 고치지 말고 알립니다: " + ", ".join(bad))
os.umask(0o077)
if step == "make" and not os.path.lexists(HOME): HOME.mkdir(mode=0o700); sync(HOME.parent)
if step == "make" and HOME.is_dir() and not HOME.is_symlink() and not any(HOME.iterdir()): write(LIST, b"")
have, want = look()
if step == "add":
    data = Path(src).read_bytes(); digest = hashlib.sha256(data).hexdigest()
    need(data, "빈 파일입니다"); need(not SECRET.search(data), "키, 암호, 토큰으로 보이는 글이 있습니다. 넣지 않았습니다")
    if have.get(name) == digest and name not in want: pass          # the last paste was cut off before the list
    else:
        same(have, want); need(name not in have, "같은 이름이 이미 있습니다. 덮지 않습니다: " + name); write(HOME / name, data)
    fd = os.open(LIST, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    with os.fdopen(fd, "wb") as f: f.write(f"{digest}  {name}\n".encode()); f.flush(); os.fsync(f.fileno())
    have, want = look()
same(have, want)
if step == "add": print("EVIDENCE_ADDED", name, want[name])
print("EVIDENCE_OK PC3", len(have))
PY
)
