( start || exit
STAGE='<S1, S2, S3, S4, 01b, open, confirm 중 하나>' EVERY='<기준 백업을 며칠마다 만드는지. NB-91과 같은 값>' SINCE='<S1이 낸 SINCE. S1이면 none>'
OLD_DAILY='<S0의 NB-267a가 낸 OLD_DAILY의 = 뒤>' MOVED='<NB-229c 바로 뒤 NB-213이 낸 쌓인 WAL의 GiB 숫자. 예: 0.42>'
case "$STAGE:$SINCE" in S1:none) ;; S[234]:20*|01b:20*|open:20*|confirm:20*) [[ $SINCE =~ ^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]];; *) false;; esac || { echo '중단: STAGE와 SINCE를 확인하세요' >&2; exit 2; }
[[ $EVERY =~ ^[1-9][0-9]?$ ]] || { echo '중단: 며칠마다인지 숫자로 적으세요' >&2; exit 2; }
[[ $OLD_DAILY =~ ^[1-9][0-9]{0,15}$ && $MOVED =~ ^(0|[1-9][0-9]{0,4})\.[0-9]{2}$ ]] || { echo '중단: OLD_DAILY는 바이트 숫자, MOVED는 0.42처럼 소수 둘째 자리까지 적으세요' >&2; exit 2; }
ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"
"$PYTHON_BIN" -I -B /var/lib/continuous-trial/wal_import_trace.py /var/lib/continuous-trial/tools "$STAGE" "$EVERY" "$SINCE" "$OLD_DAILY" "$MOVED" <<'PY'
import datetime as dt, math, os, shutil, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import pitr_archive as p
stage, every, since, old = sys.argv[2], int(sys.argv[3]), sys.argv[4], int(sys.argv[5])
moved = (int(sys.argv[6].replace(".", "")) + 1) * 1024 ** 3 // 100  # 둘째 자리 아래는 올려 셈
gib = lambda n: f"{n / 1024 ** 3:.2f}GiB"
def stop(why): print("중단: " + why, file=sys.stderr); raise SystemExit(3)
now = dt.datetime.now(dt.timezone.utc)
try:
    site = p.Site(Path("/etc/saintvision/pitr.json")); server = site.server(); check = p.check(site)
    room = p.capacity(site, backup_days=every); seen = p.status(site)
    hours = float(site.sql("SELECT extract(epoch FROM clock_timestamp()-stats_reset)/3600 FROM pg_stat_wal"))
    folder = int(site.shell('for i in 1 2 3 4 5; do v=$(du -sk "$1" 2>/dev/null) && { echo "${v%%[!0-9]*}"; exit 0; }; sleep 1; done; exit 1', site.data(), timeout=900)) * 1024  # 재는 동안 파일이 사라지면 du가 실패하므로 다시 잼
    look = lambda place: subprocess.check_output(["stat", "-f", "-c", "%i %T", place], text=True)
    where = [v.split() for v in (site.shell('stat -f -c "%i %T" "$1"', site.data()), look(site.archive), look(site.backups))]
    if {"btrfs", "zfs"} & {w[1] for w in where}: stop("btrfs와 zfs는 같은 공간을 나눠 쓰는지 이 블록이 가리지 못합니다")
    at = [int(w[0], 16) for w in where]; shared = at[0] == at[1]
    try:
        with p.offsite_folder(site): far = shutil.disk_usage(site.offsite).free; away = far + sum(f.stat().st_size for f in os.scandir(site.offsite) if f.is_file())
    except (p.Refused, OSError): away = None  # 아래에서 나머지 수치를 낸 뒤 멈춤
    kept = p.backups(site); loose = [f for f in site.backups.iterdir() if f.name.endswith(".tar.age")]
except p.Refused as error: stop(str(error))
except (OSError, ValueError, subprocess.SubprocessError) as error: stop("읽지 못했습니다: " + type(error).__name__)
span, daily, state, codes = site.keep_days + every, room["walPerDayBytes"], check.get("state"), {a["code"] for a in seen["alarms"]}
print(f"단계 {stage} 상태 {state} 통계 {hours:.1f}시간 DB 디스크 {gib(seen['dataDiskFreeBytes'])} WAL 디스크 {gib(seen['archiveDiskFreeBytes'])} 보관 실패 {seen['failedCount']}건 WAL 디스크가 DB 디스크와 {'같음' if shared else '다름'}")
short = []
def judge(name, free, amount):
    print(f"{name} 실제 여유 {'읽지 못함' if free is None else gib(free)} 필요 {gib(amount)}{'' if daily is not None else ' 이상'}")
    if free is None: short.append(f"{name}를 읽지 못했습니다")
    elif not free > amount: short.append(f"{name}가 {gib(amount - free)} 모자랍니다")
burst = 0 if stage == "confirm" else max(server["cluster"], moved)  # S1~S4의 복원과 이전 작업이 만드는 WAL. DB 전체 크기와 옮길 때 잰 양 가운데 큰 쪽
one = room["backupBytes"] or folder  # 기준 백업이 없으면 데이터 폴더 전체 크기를 씀
least = 86400 // p.ARCHIVE_TIMEOUT * server["segment"]
rate = max(least if daily is None else daily, old + least)  # 새 DB의 통계에는 서버가 꺼진 시간이 들어 있어 옛 DB의 하루보다 적을 수 있음
need = {site.archive: rate * span + burst, site.backups: one * math.ceil(span / every)}
print(f"하루: 새 DB {'아직 못 잼' if daily is None else gib(daily)} ({room['walPerDayBasis'] or '통계 부족'}), 옛 DB {gib(old + least)}. 큰 쪽 {gib(rate)} x {span}일(새 판이 더 쓰는 양은 개통 뒤 24시간을 재기 전까지 미확인), 한꺼번에 생기는 양 {gib(burst)}, 기준 백업 {gib(one)} x {math.ceil(span / every)}")
try: held = {place: sum(f.stat().st_size for f in place.iterdir() if f.is_file()) for place in need}; free = {place: shutil.disk_usage(place).free for place in need}
except OSError as error: stop("보관 폴더를 읽지 못했습니다: " + type(error).__name__)
wait = 2 * site.floor + 1.2 * burst  # NB-93 전까지 WAL은 DB 디스크에서 기다림
disks = {}
for name, key, room_now, has, amount in (("DB", at[0], seen["dataDiskFreeBytes"], 0, wait), ("WAL 보관", at[1], free[site.archive], held[site.archive], 1.2 * need[site.archive]), ("기준 백업", at[2], free[site.backups], held[site.backups], 1.2 * need[site.backups])):
    disk = disks.setdefault(key, [[], room_now, 0, 0]); disk[0].append(name); disk[1] = min(disk[1], room_now); disk[2] += has; disk[3] += amount
for names, room_now, has, amount in disks.values(): judge(" + ".join(names) + " 디스크", room_now + has, amount)  # 같은 디스크에 두는 것은 필요량을 더해 한 번만 견줌
space = free[site.archive] - (wait if shared else 0)  # 지금 빈 공간만. 이미 쌓인 파일은 여유로 치지 않음
if at[1] == at[2]: space -= max(0, need[site.backups] - held[site.backups])  # 앞으로 만들 기준 백업
left = [max(0, space) / rate] + ([] if away is None else [far / rate])
print(f"남은 날 WAL 보관 디스크 {left[0]:.1f} 복원 PC {'읽지 못함' if away is None else f'{left[1]:.1f}'} 짧은 쪽 {min(left):.1f}{'' if daily is not None else ' 이하'}")
judge("복원 PC의 보관 폴더", away, 1.2 * need[site.archive])
if stage in ("S2", "S3", "S4", "01b", "open") and now > dt.datetime.fromisoformat(since.replace("Z", "+00:00")) + dt.timedelta(days=every):
    stop(f"켠 뒤 {every}일이 지났습니다. 더 가지 않고 NB-96으로 끕니다")
if stage == "open" and hours * 3600 < (now - dt.datetime.fromisoformat(since.replace("Z", "+00:00"))).total_seconds(): stop("S1 뒤에 통계가 처음부터 다시 쌓였습니다. 서버를 켜지 않습니다")
want = {"S1": ("off", "on-after-restart"), "open": ("on",), "confirm": ("on",)}.get(stage, ("on-after-restart",))
if state not in want: stop(f"보관 상태가 {state}입니다. 이 단계에서는 {' 또는 '.join(want)}여야 합니다")
odd = codes - {"confirm": set(), "open": {"NO_BASE_BACKUP"}}.get(stage, {"ARCHIVING_NOT_ON", "NO_BASE_BACKUP"})
if odd: stop("경보가 있습니다: " + " ".join(sorted(odd)))
if not check["ready"]: stop("NB-91의 점검이 통과하지 않습니다: " + "; ".join(check["problems"]))
if daily is None: stop(f"하루 WAL 양을 아직 잴 수 없습니다. 통계가 {hours:.1f}시간째입니다. {max(0, 24 - hours):.1f}시간 더 기다려야 합니다")
if room["enough"] is False: stop("; ".join(["enough가 false입니다. 디스크가 모자랍니다", *short]))
if stage == "confirm":
    if room["enough"] is not True: stop("enough가 아직 true가 아닙니다. 재지 못한 것: " + " ".join(room["unmeasured"]))
elif room["enough"] is None:
    if room["backupBytes"] is not None or kept or loose: stop("enough가 null인 까닭이 기준 백업 없음이 아닙니다. 재지 못한 것: " + " ".join(room["unmeasured"]))
    print("NULL_REASON 기준 백업이 아직 없음. 이것 하나뿐임")
if short: stop("; ".join(short))
if stage == "S1": print(f"CAPACITY_PROVISIONAL_OK SINCE={now:%Y-%m-%dT%H:%M:%SZ} 마지막 {now + dt.timedelta(days=every):%Y-%m-%dT%H:%M:%SZ}")
else: print("CAPACITY_CONFIRMED enough=true" if stage == "confirm" else f"CAPACITY_STILL_OK {stage}")
PY
)
