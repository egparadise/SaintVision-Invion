filled() { local a; for a; do case "$a" in "") echo "중단: 빈 값이 있습니다" >&2; return 2;; *"<"*">"*) echo "중단: 채우지 않은 값: $a" >&2; return 2;; esac; done; }
files() { local f; filled "$@" || return; for f; do [[ $f = /* && -f $f && ! -L $f ]] || { echo "중단: 절대 경로의 파일이 아닙니다: $f" >&2; return 2; }; done; }
ready() { local n v ok; for n; do v="${!n-}"; ok=0; case "$n" in
    *SHA) [[ $v =~ ^[0-9a-f]{40}$ ]] && ok=1;; PY|*PYTHON*) [[ $v = /* && -x $v ]] && ok=1;; *NODE) filled "$v" && ok=1;;
    *) [[ $v = /* && $v != /tmp && $v != /tmp/* && -d $v && ! -L $v ]] && ok=1;; esac
  if [ $ok = 1 ]; then echo "$n=$v"; else echo "중단: $n 값을 고쳐 다시 붙이세요: $v" >&2; unset "$n"; fi; done; }
start() { set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
readenv() { local f="$1"; shift; files "$f"; readonly REPO APPROVED_SHA "$@"; exec 3>&2; trap 'echo "중단: 환경 파일을 읽지 못했습니다. 종료 코드 $?" >&3' EXIT; set -a; . "$f" >/dev/null 2>&1; set +a; exec 3>&-; trap 'echo "종료 코드 $?"' EXIT; }
tooldir() { filled "$@" "${APPROVED_SHA-}" || return; unset PYTHONPATH; export PYTHONDONTWRITEBYTECODE=1
  cd -P -- "$1" && [ -O . ] && [ -O tools/pc3_restore.py ] && [ "$(git rev-parse HEAD)" = "$APPROVED_SHA" ] && [ -z "$(git status --porcelain --untracked-files=all --ignored -- tools || echo x)" ] && [ -z "$(git ls-files -v -- tools | grep -v '^H ')" ] || { echo '중단: 복원 도구 폴더가 이 계정이 소유한 승인 커밋의 깨끗한 체크아웃이 아닙니다' >&2; return 2; }
  [ -z "${2-}" ] || [[ $PWD/ != "$(cd -P -- "$2" && pwd)"/* ]] || { echo '중단: 복원 도구 폴더가 운영 폴더와 분리되지 않았습니다' >&2; return 2; }; }
restored() { "$1" -I -c 'import json, sys
r = json.load(open(sys.argv[1]))
if r.get("pinConfirmed") is not True or r.get("contentMatched") is not True: raise SystemExit("중단: 복원 확인 값이 true가 아닙니다")
print("RESTORE_OK", r["revision"], "manifestSha256=" + r["manifestSha256"], "archiveSha256=" + r["archiveSha256"])' "$2"; }
run() { filled "$@" || return; "$@"; }
save() { local name="$1" dir rc=0; filled "$@" || return; shift
  case "$name" in */*|.*|-*) echo "중단: 파일 이름이 잘못됨: $name" >&2; return 2;; esac
  dir="$(mktemp -d "${PRIVATE:?}/out.XXXXXX")" || return; (umask 077; "$@" >"$dir/$name") || rc=$?
  [ $rc != 0 ] || [ -s "$dir/$name" ] || rc=1
  if [ $rc = 0 ]; then echo "저장: $dir/$name"; else mv "$dir/$name" "$dir/$name.failed"; echo "실패: 저장하지 않았습니다" >&2; fi; return $rc; }
sure() { local what="$1" target="$2" why="$3" again code; filled "$@" || return; shift 3
  printf '%s\n  대상: %s\n  사유: %s\n' "$what" "$target" "$why"
  while read -r -s -t 0.2 -N 4096 again </dev/tty; do :; done
  code="$(od -An -N4 -tu4 /dev/urandom)"; code=$(( code % 9000 + 1000 ))
  read -r -p "대상 이름과 번호를 한 칸 띄어 적으세요. 번호 $code: " again </dev/tty
  [ "$again" = "$target $code" ] || { echo "중단: 대상이나 번호가 다릅니다. 실행하지 않았습니다" >&2; return 2; }; "$@"; }
askdsn() { read -r -s -p 'DSN(화면에 나오지 않음): ' INV_PROVISION_DSN </dev/tty; echo
  [ -n "$INV_PROVISION_DSN" ] || { echo '중단: DSN이 비었습니다' >&2; return 2; }; }

REPO=$PWD
PYTHON_BIN=/usr/bin/python3
( start || exit
STAGE=S1 EVERY=7 SINCE=none
case "$STAGE:$SINCE" in S1:none) ;; S[234]:20*|01b:20*|confirm:20*) [[ $SINCE =~ ^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]];; *) false;; esac || { echo '중단: STAGE와 SINCE를 확인하세요' >&2; exit 2; }
[[ $EVERY =~ ^[1-9][0-9]?$ ]] || { echo '중단: 며칠마다인지 숫자로 적으세요' >&2; exit 2; }
ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"
"$PYTHON_BIN" -I -B /var/lib/continuous-trial/wal_import_trace.py /var/lib/continuous-trial/tools "$STAGE" "$EVERY" "$SINCE" <<'PY'
import datetime as dt, math, os, shutil, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import pitr_archive as p
stage, every, since = sys.argv[2], int(sys.argv[3]), sys.argv[4]
gib = lambda n: f"{n / 1024 ** 3:.2f}GiB"
def stop(why): print("중단: " + why, file=sys.stderr); raise SystemExit(3)
now = dt.datetime.now(dt.timezone.utc)
try:
    site = p.Site(Path("/etc/saintvision/pitr.json")); server = site.server(); check = p.check(site)
    room = p.capacity(site, backup_days=every); seen = p.status(site)
    hours = float(site.sql("SELECT extract(epoch FROM clock_timestamp()-stats_reset)/3600 FROM pg_stat_wal"))
    folder = int(site.shell('du -sk "$1" 2>/dev/null | cut -f1', site.data(), timeout=900)) * 1024
    shared = int(site.shell('stat -f -c %i "$1"', site.data()), 16) == int(subprocess.check_output(["stat", "-f", "-c", "%i", site.archive]), 16)
    there = 0
    if site.offsite:
        with p.offsite_folder(site): there = sum(f.stat().st_size for f in os.scandir(site.offsite) if f.is_file())
    kept = p.backups(site); loose = [f for f in site.backups.iterdir() if f.name.endswith(".tar.age")]
except p.Refused as error: stop(str(error))
except (OSError, ValueError, subprocess.SubprocessError) as error: stop("읽지 못했습니다: " + type(error).__name__)
span, daily, state, codes = site.keep_days + every, room["walPerDayBytes"], check.get("state"), {a["code"] for a in seen["alarms"]}
print(f"단계 {stage} 상태 {state} 통계 {hours:.1f}시간 DB 디스크 {gib(seen['dataDiskFreeBytes'])} WAL 디스크 {gib(seen['archiveDiskFreeBytes'])} 보관 실패 {seen['failedCount']}건 WAL 디스크가 DB 디스크와 {'같음' if shared else '다름'}")
if stage in ("S2", "S3", "S4", "01b") and now > dt.datetime.fromisoformat(since.replace("Z", "+00:00")) + dt.timedelta(days=every):
    stop(f"켠 뒤 {every}일이 지났습니다. 더 가지 않고 NB-96으로 끕니다")
want = {"S1": ("off", "on-after-restart"), "confirm": ("on",)}.get(stage, ("on-after-restart",))
if state not in want: stop(f"보관 상태가 {state}입니다. 이 단계에서는 {' 또는 '.join(want)}여야 합니다")
odd = codes - (set() if stage == "confirm" else {"ARCHIVING_NOT_ON", "NO_BASE_BACKUP"})
if odd: stop("경보가 있습니다: " + " ".join(sorted(odd)))
if not check["ready"]: stop("NB-91의 점검이 통과하지 않습니다: " + "; ".join(check["problems"]))
if daily is None: stop(f"하루 WAL 양을 아직 잴 수 없습니다. 통계가 {hours:.1f}시간째입니다. {max(0, 24 - hours):.1f}시간 더 기다려야 합니다")
if room["enough"] is False: stop("enough가 false입니다. 디스크가 모자랍니다")
if stage == "confirm":
    if room["enough"] is not True: stop("enough가 아직 true가 아닙니다. 재지 못한 것: " + " ".join(room["unmeasured"]))
elif room["enough"] is None:
    if room["backupBytes"] is not None or kept or loose: stop("enough가 null인 까닭이 기준 백업 없음이 아닙니다. 재지 못한 것: " + " ".join(room["unmeasured"]))
    print("NULL_REASON 기준 백업이 아직 없음. 이것 하나뿐임")
burst = 0 if stage == "confirm" else server["cluster"]  # S1~S4의 복원과 이전 작업이 만드는 WAL. 잰 값이 없어 DB 전체 크기 한 번분
one = room["backupBytes"] or folder  # 기준 백업이 없으면 데이터 폴더 전체 크기를 씀
need = {site.archive: daily * span + burst, site.backups: one * math.ceil(span / every)}
print(f"하루 {gib(daily)} ({room['walPerDayBasis']}) x {span}일, 한꺼번에 생기는 양 {gib(burst)}, 기준 백업 {gib(one)} x {math.ceil(span / every)}")
disks = {}
for place, amount in need.items():
    disk = disks.setdefault(place.stat().st_dev, [shutil.disk_usage(place).free - (2 * site.floor if shared and place == site.archive else 0), 0])
    disk[0] += sum(f.stat().st_size for f in place.iterdir() if f.is_file()); disk[1] += amount
for free, amount in disks.values():
    print(f"보관 디스크 쓸 수 있음 {gib(free)} 필요 {gib(1.2 * amount)}")
    if not free > 1.2 * amount: stop(f"보관 디스크가 {gib(1.2 * amount - free)} 모자랍니다")
away, far = shutil.disk_usage(site.offsite).free + there, 1.2 * need[site.archive]
print(f"복원 PC 쓸 수 있음 {gib(away)} 필요 {gib(far)}")
if not away > far: stop(f"복원 PC의 보관 폴더가 {gib(far - away)} 모자랍니다")
least = 2 * site.floor + 1.2 * burst  # NB-93 전까지 WAL은 DB 디스크에서 기다림
print(f"DB 디스크 남음 {gib(seen['dataDiskFreeBytes'])} 최소 {gib(least)}")
if seen["dataDiskFreeBytes"] < least: stop(f"DB 디스크가 {gib(least - seen['dataDiskFreeBytes'])} 모자랍니다")
if stage == "S1": print(f"CAPACITY_PROVISIONAL_OK SINCE={now:%Y-%m-%dT%H:%M:%SZ} 마지막 {now + dt.timedelta(days=every):%Y-%m-%dT%H:%M:%SZ}")
else: print("CAPACITY_CONFIRMED enough=true" if stage == "confirm" else f"CAPACITY_STILL_OK {stage}")
PY
)
