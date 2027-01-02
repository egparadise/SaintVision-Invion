( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<before 또는 after>'
API='<before면 NB-230에 적은 옛 API의 전체 번호 64자. after면 none>'
FIRST='<after면 옛 서버를 처음 멈췄을 때 적은 OLD_FOLDERS_SHA의 64자. before면 none>'
SEEN='<after면 로그인, 로그아웃, 다시 로그인과 작업 공간 번호가 모두 같았는지 same 또는 no. before면 none>'
env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 "${PYTHON_BIN:?}" -IB - "$STEP" "$API" "$FIRST" "$SEEN" <<'PY'
import datetime, hashlib, json, os, re, stat, subprocess, sys, tempfile, time
from pathlib import Path
HOME, HOURS = Path("/var/lib/sv-old-stack"), 72
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(*args):
    r = subprocess.run(["docker", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    need(r.returncode == 0, "Docker를 읽지 못했습니다")
    return r.stdout
def read(path):
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1 and not s.st_mode & 0o022, "기록 파일의 소유자나 권한이 다릅니다: " + path.name)
    return path.read_bytes()
def sha(data): return hashlib.sha256(data).hexdigest()
def when(text): return int(datetime.datetime.fromisoformat(re.sub(r"(\.\d{6})\d*", r"\1", text).replace("Z", "+00:00")).timestamp())
def kst(t): return datetime.datetime.fromtimestamp(t, datetime.timezone(datetime.timedelta(hours=9))).strftime("%m-%d %H:%M:%S")
def one(name):
    d, = json.loads(docker("inspect", "--type", "container", name)); return d
def before(api):
    need(re.fullmatch("[0-9a-f]{64}", api), "옛 API의 전체 번호를 적습니다")
    d = one(api)
    need(d["Id"] == api and d["State"]["Running"], "옛 API가 켜져 있지 않습니다")
    env = dict(x.split("=", 1) for x in d["Config"]["Env"] if "=" in x)
    config = json.loads(docker("exec", api, "cat", env["INV_API_CONFIG"]))
    left = json.loads(docker("exec", api, "cat", config["identity"]["jwks_file"]))["expiresAt"] - int(time.time())
    print("옛 서버가 로그인을 확인하는 자료의 남은 시간:", left // 3600, "시간")
    need(left >= HOURS * 3600, f"{HOURS}시간이 남지 않았습니다. 이대로 멈추면 나중에 옛 서버로 돌아가지 못할 수 있습니다. 멈추지 않고 알립니다")
    print("OLD_LOGIN_KEEPS", left // 3600)
def after(first, seen):
    need(re.fullmatch("[0-9a-f]{64}", first), "처음 멈췄을 때의 OLD_FOLDERS_SHA 64자를 적습니다")
    need(seen == "same", "사람이 본 것이 same이 아닙니다. 더 진행하지 않고 알립니다")
    number = lambda p: int(p.name.rpartition("-")[2])
    past = sorted((p for p in HOME.iterdir() if re.fullmatch(r"record\.back-\d+", p.name)), key=number)
    need(past and os.path.lexists(HOME / "record"), "옛 서버를 켰다가 다시 멈춘 기록이 없습니다")
    back = number(past[-1]); record = read(HOME / "record")
    need(read(past[-1]) == record, "두 번 멈출 때의 프로그램, 설정, DB의 판이나 세대가 다릅니다")
    empty = sorted((p for p in HOME.iterdir() if re.fullmatch(r"folders-empty\.back-\d+", p.name)), key=number)
    need(empty and 0 <= back - number(empty[-1]) <= 120, "처음 멈췄을 때의 폴더 기록이 없습니다")
    need(sha(read(empty[-1])) == sha(read(HOME / "folders-empty")) == first, "두 번 멈출 때의 폴더 기록이 다릅니다")
    rows = [x.split("|") for x in record.decode().splitlines()[:7]]
    need(len(rows) == 7 and all(re.fullmatch("[0-9a-f]{64}", x[0]) for x in rows), "멈춘 기록을 읽지 못했습니다")
    on, off = [], []
    for row in rows[:6]:
        d = one(row[0]); s = d["State"]
        need(d["Image"] == row[1] and not s["Running"], "옛 프로그램이 멈춰 있지 않습니다")
        on.append(when(s["StartedAt"])); off.append(when(s["FinishedAt"]))
    need(back - 600 <= min(on) and max(on) <= back + 1 and min(off) >= back, "옛 프로그램이 그때 다시 켜졌다가 멈춘 것이 아닙니다")
    need(one(rows[6][0])["State"]["Running"], "옛 DB가 켜져 있지 않습니다")
    text = "".join(x + "\n" for x in ("OLD_STACK_RETURNED|1", f"ON|{min(on)}|{max(on)}", f"BACK|{back}", f"OFF|{min(off)}|{max(off)}", "RECORD|" + sha(record), "FOLDERS|" + first, "PERSON|" + seen)).encode()
    out = HOME / "return-proof"
    if os.path.lexists(out): need(read(out) == text, "앞서 남긴 기록과 다릅니다. 지우지 말고 알립니다")
    else:
        fd, name = tempfile.mkstemp(prefix=".return-proof.", dir=HOME)
        with os.fdopen(fd, "wb") as f: f.write(text); f.flush(); os.fsync(f.fileno())
        os.link(name, out); os.unlink(name)
        fd = os.open(HOME, os.O_DIRECTORY); os.fsync(fd); os.close(fd)
    print("다시 켠 때", kst(min(on)), " 다시 멈춘 때", kst(max(off)), "(한국 시각)")
    print("OLD_STACK_RETURNED", sha(text))
step, api, first, seen = sys.argv[1:]
try:
    need(step in ("before", "after"), "STEP을 고치세요")
    before(api) if step == "before" else after(first, seen)
except (KeyError, IndexError, TypeError, ValueError, OSError, AttributeError, subprocess.SubprocessError): raise SystemExit("중단: 옛 서버의 기록이나 상태를 읽지 못했습니다. 지우지 말고 알립니다") from None
PY
)
