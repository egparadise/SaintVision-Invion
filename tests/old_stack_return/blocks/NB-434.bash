( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
SEEN='<평소 주소에서 로그인, 로그아웃, 다시 로그인이 되고 작업 공간 번호가 적어 둔 것과 같으면 same, 하나라도 아니면 no>'
env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 "${PYTHON_BIN:?}" -IB - "$SEEN" <<'PY'
import json, os, re, stat, subprocess, sys, time
from pathlib import Path
HOME, SECONDS = Path("/var/lib/sv-old-stack"), 60
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def look(ids):
    r = subprocess.run(["docker", "inspect", "--type", "container", *ids], capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    need(r.returncode == 0, "Docker를 읽지 못했습니다")
    return {d["Id"]: (d["Name"].lstrip("/"), d["State"]["Status"], d["State"]["StartedAt"], d["RestartCount"]) for d in json.loads(r.stdout)}
def main(seen):
    need(seen in ("same", "no"), "SEEN은 same 또는 no입니다")
    past = [p for p in HOME.iterdir() if re.fullmatch(r"record\.back-\d+", p.name)]
    need(past and not os.path.lexists(HOME / "record"), "NB-230의 back이 아직 끝나지 않았습니다. OLD_STACK_RESTORED를 먼저 봅니다")
    last = max(past, key=lambda p: int(p.name.rpartition("-")[2])); s = last.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "기록 파일의 소유자나 권한이 다릅니다")
    ids = [x.split("|")[0] for x in last.read_text().splitlines()[:7]]
    need(len(set(ids)) == 7 and all(re.fullmatch("[0-9a-f]{64}", x) for x in ids), "되돌린 기록을 읽지 못했습니다")
    first = look(ids); end = time.monotonic() + SECONDS
    need(set(first) == set(ids), "되돌린 기록의 프로그램을 모두 찾지 못했습니다")
    print(f"옛 프로그램 일곱 개를 {SECONDS}초 동안 봅니다")
    while True:
        now = look(ids)
        bad = [now[i][0] for i in ids if now[i][1] != "running" or now[i] != first[i]]
        need(not bad, "옛 서버가 돌아오지 않았습니다. 켜져 있지 않거나 계속 다시 시작합니다: " + ", ".join(bad) + ". 새로 멈추거나 지우지 말고 NB-435를 look으로 붙입니다")
        if time.monotonic() >= end: break
        time.sleep(5)
    need(seen == "same", "프로그램은 켜져 있지만 사람이 본 것이 same이 아닙니다. 돌아온 것으로 보지 않고 알립니다")
    print("OLD_STACK_ALIVE", SECONDS)
try: main(sys.argv[1])
except (KeyError, IndexError, TypeError, ValueError, OSError, subprocess.SubprocessError): raise SystemExit("중단: 옛 서버의 기록이나 상태를 읽지 못했습니다. 지우지 말고 알립니다") from None
PY
)
