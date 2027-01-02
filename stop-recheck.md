### NB-378 (PC3 root. NB-258b 다음, NB-258c 바로 전. NB-T0과 NB-T1)

PC3 본체에서도 같은 확인을 한다. NB-136b 때 적은 값과 폴더를 그대로 쓴다. 서명한 증거의 기한은 늘어나지 않는다. 파일을 만들거나 서버를 켜지 않는다.

```bash
( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: PC3 root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
TENANT='<조직 UUID>' EPOCH='<복구 세대 UUID>'
STATE='<NB-136b의 STATE>' OUT='<NB-136b의 OUT>' PIN='<NB-136b가 낸 해시>'
filled "$TENANT" "$EPOCH" "$PIN"
files "$STATE/admin.dsn" "$OUT/stopped.json"
"$PYTHON_BIN" -I -B - "${REPO:?}/tools" "$TENANT" "$EPOCH" "$STATE" "$OUT" "$PIN" <<'PY'
import sys, stat
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import psycopg
import node_writer_evidence as w
tenant, epoch, state, out, pin = sys.argv[2:]
def private(path):
    info = w.secure(path).lstat()
    w.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o077, "private")
    return path
try:
    record = Path(out) / "stopped.json"
    with private(record).open("rb") as f:
        raw = f.read(32769)
    w.require(w.digest(raw) == pin, "pin")
    old = w.checked(raw)
    w.require((old["tenant"], old["epoch"]) == (tenant, epoch), "scope")
    dsn = private(Path(state) / "admin.dsn").read_text("utf-8").strip()
    w.require(bool(dsn), "state")
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        now = w.evidence(conn, tenant)
    now["expires"] = old["expires"]
    w.require(w.canonical(now) == raw, "changed")
    with private(record).open("rb") as f:
        w.require(f.read(32769) == raw, "changed")
    w.checked(raw)
except Exception:
    raise SystemExit("중단: 원래 정지 상태와 기한을 확인하지 못했습니다. 설치하지 말고 알립니다.") from None
print("STOP_RECHECK_OK", pin, old["expires"])
PY
)
```

**정답**은 STOP_RECHECK_OK, 처음 적은 해시, 원래 만료와 종료 코드 0이다. 곧바로 같은 OUT과 PIN으로 NB-258c, NB-136d, NB-263a begin을 한다. 접속 실패나 다른 결과면 반복 접속하거나 서명을 설치하지 않는다. PC3 본체에서 정지 상태를 보존하고 총괄에게 알린다. begin 여부를 확인하기 전에 서버를 켜지 않는다.
