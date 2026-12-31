# 시점 복구 설정과 확인

운영 DB의 변경 기록(WAL)을 계속 보관해, 정한 시각으로 되돌릴 수 있게 한다. 도구는 `tools/pitr_archive.py`, 설명은 `docs/pitr-operations.md`다. **Claude B의 검토와 도구 커밋의 후보 반영이 끝나기 전에는 현장에서 쓰지 않는다.**

| 블록 | 어디서 | 하는 일 | 운영 DB |
|---|---|---|---|
| `NB-90a` | 복원 PC | WAL을 받을 폴더를 만든다 | 그대로 |
| `NB-90b` | PC3 | 설정 파일을 두고 복원 PC 폴더를 항상 연결한다 | 그대로 |
| `NB-91` | PC3 | 켜기 전 점검, 7일과 35일에 필요한 디스크 | 읽기만 |
| `NB-92` | PC3 | 켜기 | 설정 저장. 고르면 재시작 |
| `NB-93` | PC3 | 확인하고 1분 타이머를 켠다 | WAL 파일 한 개를 일찍 닫는다 |
| `NB-94` | PC3 | 상태 보기 | 읽기만 |
| `NB-95` | PC3 | 필요 없어진 WAL 정리 | 읽기만 |
| `NB-96` | PC3 | 끄기, 되돌리기 | 설정 삭제. 고르면 재시작 |
| `NB-97` | 복원 PC | 별도 서버로 복구 | 닿지 않음 |
| `NB-98a`, `NB-98b` | PC3, 복원 PC | AC-11에 낼 보관 원본을 뽑는다 | 읽기만 |

## 언제 하는가

- **`NB-90a`~`NB-92`는 `01b-1` 바로 전에 `RESTART=no`로 한다.** `01b-1`이 PostgreSQL 컨테이너를 다시 만들 때 함께 켜지므로 따로 멈추지 않는다. `01b-1`이 끝나면 바로 `NB-93`을 한다. `11단계`는 보관이 켜져 있어야 시작한다.
- `01b-1` 뒤에 켤 때만 `RESTART=yes`다. DB가 한 번 재시작된다. 시험 환경에서는 1초 안팎이었고 PC3에서는 재지 않았다. **재시작하면 그 전에 만든 백업 영수증을 못 쓴다.** 다음 배포나 되돌리기 전에 새 백업과 영수증을 만든다.
- `14단계` 관측 중과 `15b` 측정 중에는 켜거나 끄지 않는다. `11단계` 첫 기록을 준비하는 동안에는 `NB-93`도 하지 않는다. WAL 파일을 일찍 닫기 때문이다.
- 기준 백업(`NB-82a`)은 `NB-93`이 통과한 뒤에 한다. 그 전까지 `NB-94`에 `NO_BASE_BACKUP`이 나오는 것은 정상이다.

## 준비

- **한 계정**: PC3의 모든 블록은 `NB-82a`를 하는 계정으로 한다. 이 계정이 Docker를 쓸 수 있고, WAL 보관 폴더와 `NB-82a`의 보관 폴더를 `0700`으로 소유해야 한다. 타이머도 이 계정으로 돈다. 설치하는 명령만 `sudo`를 쓴다.
- PC3에 `age`, `sshfs`, `fusermount3`가 있어야 한다. 이 계정이 복원 PC에 암호 없이 접속할 수 있어야 하고, 복원 PC의 지문은 미리 확인해 둔다.
- 보관 장소는 별도 복원 PC다. PC5에는 두지 않는다. 복구 식별 키는 복원 PC에만 둔다.
- 설정 파일. `/etc/saintvision/pitr.json`에 놓이며 일곱 칸이 모두 있어야 한다. **보관 기간은 이 파일의 `keepDays`에서만 바꾼다.** 기본은 7이고 7보다 짧게는 할 수 없다. 35일로 바꾸는 것은 소유자가 정한다.

```json
{"container": "<운영 PostgreSQL 컨테이너 이름>", "archive": "<PC3의 WAL 보관 폴더>", "backups": "<NB-82a의 KEEP 폴더>",
 "offsite": "<PC3의 WAL용 연결 폴더>", "recipient": "<복구용 공개 키 age1>", "minFreeGiB": <정수>, "keepDays": 7}
```

- `minFreeGiB`는 DB 디스크에 꼭 남겨 둘 용량이다. `max_wal_size`의 1.5배 이상이어야 하며, 모자라면 `NB-91`이 알려 준다.

### NB-90a (복원 PC. `NB-T0` 다음)

```bash
( start || exit
FAR_WAL='<복원 PC의 새 WAL 보관 폴더>'
filled "$FAR_WAL"; [[ $FAR_WAL =~ ^/[A-Za-z0-9._/-]+$ && ! -e $FAR_WAL ]] || { echo '중단: 절대 경로의 새 폴더가 아닙니다' >&2; exit 2; }
(umask 077; mkdir -- "$FAR_WAL"); df -h -- "$FAR_WAL"
echo "FAR_WAL_OK $(id -un) $FAR_WAL"
)
```

### NB-90b (PC3. `NB-T0`, `NB-T1` 다음)

```bash
( start || exit
CONFIG='<작성한 설정 파일>' FAR_HOST='<계정@복원 PC>' FAR_WAL='<NB-90a의 폴더>' SEEN='<설정 파일의 offsite 폴더>'
filled "$FAR_HOST" "$FAR_WAL"; files "$CONFIG"; ready REPO SEEN PYTHON_BIN; : "${REPO:?}" "${SEEN:?}" "${PYTHON_BIN:?}"
[[ $FAR_WAL =~ ^/[A-Za-z0-9._/-]+$ && $FAR_HOST =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9.:-]+$ && $SEEN =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo '중단: 복원 PC나 폴더의 형식이 다릅니다' >&2; exit 2; }
[ "$(id -u)" != 0 ] && docker version >/dev/null || { echo '중단: Docker를 쓸 수 있는 일반 계정으로 하세요' >&2; exit 2; }
"$PYTHON_BIN" -I -c 'import json, sys; raise SystemExit(json.load(open(sys.argv[1]))["offsite"] != sys.argv[2])' "$CONFIG" "$SEEN" || { echo '중단: SEEN이 설정 파일의 offsite와 다릅니다' >&2; exit 2; }
"$PYTHON_BIN" -I -c 'import json, os, sys; c = json.load(open(sys.argv[1])); raise SystemExit(any(os.path.realpath(c[k]).startswith(("/home/", "/root/", "/run/user/", "/tmp/", "/var/tmp/")) for k in ("archive", "backups", "offsite")))' "$CONFIG" || { echo '중단: 타이머가 읽지 못하는 자리입니다. 세 폴더를 /home, /root, /run/user, /tmp 밖에 두세요' >&2; exit 2; }
[ -z "$(ls -A -- "$SEEN")" ] && ! mountpoint -q -- "$SEEN" || { echo '중단: 연결 폴더가 비어 있지 않거나 이미 연결됐습니다' >&2; exit 2; }
sudo -v </dev/tty
work="$(mktemp -d "${PRIVATE:?}/pitr.XXXXXX")"
printf 'FAR=%s:%s\nSEEN=%s\n' "$FAR_HOST" "$FAR_WAL" "$SEEN" >"$work/offsite.env"; printf '[Service]\nUser=%s\n' "$(id -un)" >"$work/account.conf"
[ -d /etc/saintvision ] || sudo install -d -m 0755 /etc/saintvision
sudo install -m 0640 -g "$(id -gn)" "$CONFIG" /etc/saintvision/pitr.json; sudo install -m 0600 "$work/offsite.env" /etc/saintvision/pitr-offsite.env
[ -r /etc/saintvision/pitr.json ] || { echo '중단: 이 계정이 /etc/saintvision/pitr.json을 읽지 못합니다. 폴더 권한을 바꾸지 말고 보고하세요' >&2; exit 2; }
for unit in sv-pitr-offsite sv-pitr-collect; do sudo install -D -m 0644 "$work/account.conf" "/etc/systemd/system/$unit.service.d/account.conf"; done
sudo install -m 0644 "$REPO/deploy/release/sv-pitr-offsite.service" /etc/systemd/system/
sudo systemctl daemon-reload; sudo systemctl enable --now sv-pitr-offsite.service
for i in $(seq 30); do mountpoint -q -- "$SEEN" && break; sleep 1; done
mountpoint -q -- "$SEEN" || { echo '중단: 복원 PC가 연결되지 않았습니다. journalctl -u sv-pitr-offsite.service를 확인하세요' >&2; exit 2; }
"$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json offsite-init
echo OFFSITE_READY
)
```

- 다시 할 때는 먼저 `sudo systemctl disable --now sv-pitr-offsite.service`를 하고 같은 블록을 붙인다.
- 연결이 끊기면 서비스가 15초마다 다시 연결한다. 끊긴 동안 WAL은 PC3에 남고 `NB-94`에 `OFF_SITE_UNAVAILABLE`이 나온다.

### NB-91 (PC3. 켜기 전 점검. 아무것도 바꾸지 않는다)

```bash
( start || exit
EVERY='<기준 백업을 며칠마다 만드는지. 예: 7>'
[[ $EVERY =~ ^[1-9][0-9]?$ ]] || { echo '중단: 며칠마다인지 숫자로 적으세요' >&2; exit 2; }
ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
rc=0; tool check || rc=$?
size=0; tool capacity --backup-every-days "$EVERY" || size=$?
[ $rc = 0 ] && echo CHECK_OK || echo 'CHECK_NOT_READY: problems에 적힌 것을 먼저 고칩니다' >&2
[ $size = 0 ] && echo CAPACITY_OK || echo 'CAPACITY_NOT_CONFIRMED: 디스크가 모자라거나 아직 재지 못했습니다' >&2
exit $rc
)
```

- `needs`에 7일과 35일에 필요한 용량이 함께 나온다. `enough`가 `true`면 20% 여유를 두고 충분하다.
- **`null`과 `unmeasured`는 아직 재지 못했다는 뜻이다.** 짐작해 채우지 않는다. 처음 켜기 전에는 기준 백업 크기가 없어 `CAPACITY_NOT_CONFIRMED`가 정상이다. 켜고 하루가 지나고 기준 백업을 만든 뒤 다시 붙여 확정한다.
- `walPerDayBasis`가 `archived`면 보관 폴더에서 가장 많았던 24시간의 실제 양이다. `written-plus-timeout-ceiling`이면 하루 평균 기록량에 5분마다 파일을 닫을 때의 최대치를 더한 값이라 실제보다 크다.
- `keptWithoutBreakSince`는 WAL이 끊김 없이 이어지기 시작한 시각, `recoverableSince`는 끝난 기준 백업까지 있어 실제로 되돌릴 수 있는 가장 이른 시각이다.

### NB-92 (PC3. 켜기)

```bash
( start || exit
CONTAINER='<운영 PostgreSQL 컨테이너 이름>' RESTART='<01b-1 전이면 no, 지금 DB를 재시작하면 yes>'
[[ $RESTART = no || $RESTART = yes ]] || { echo '중단: RESTART는 no 또는 yes입니다' >&2; exit 2; }
filled "$CONTAINER"; ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
"$PYTHON_BIN" -I -c 'import json, sys; raise SystemExit(json.load(open("/etc/saintvision/pitr.json"))["container"] != sys.argv[1])' "$CONTAINER" || { echo '중단: 설정 파일의 컨테이너와 다릅니다' >&2; exit 2; }
tool check
if [ $RESTART = yes ]; then sure 'WAL 보관을 켜고 운영 DB를 지금 재시작합니다. 접속이 끊기고 이전 백업 영수증을 못 쓰게 됩니다.' "$CONTAINER" '시점 복구 준비' tool enable --restart
else sure 'WAL 보관 설정을 저장합니다. 다음에 DB가 시작될 때 켜집니다.' "$CONTAINER" '시점 복구 준비' tool enable; fi
echo "ENABLE_DONE RESTART=$RESTART"
)
```

- `RESTART=no`면 `state`가 `on-after-restart`다. 끊기면 같은 블록을 다시 붙인다. 어느 단계에서 끊겨도 DB는 시작된다.
- 화면에 `the database did not answer within 300 seconds`가 나오면 컨테이너를 지우지 말고 바로 보고한다.

### NB-93 (PC3. 보관 확인과 타이머. `01b-1`이 끝난 뒤)

```bash
( start || exit
ready REPO PYTHON_BIN APPROVED_SHA; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
cmp -- "$REPO/tools/pitr_archive.py" /opt/saintvision/current/tools/pitr_archive.py || { echo '중단: 설치된 릴리스의 도구가 승인된 것과 다릅니다' >&2; exit 2; }
tool verify --switch
sudo -v </dev/tty
sudo install -m 0644 "$REPO/deploy/release/sv-pitr-collect.service" "$REPO/deploy/release/sv-pitr-collect.timer" /etc/systemd/system/
sudo systemctl daemon-reload; sudo systemctl enable --now sv-pitr-collect.timer
since="$(date +%s)"; sleep 130
sudo journalctl -u sv-pitr-collect.service --since "@$since" -o cat --no-pager | "$PYTHON_BIN" -I -c 'import json, sys
rows = [json.loads(line) for line in sys.stdin if line.startswith("{")]
seen = [r for r in rows if "alarms" in r]
refused = [r["refused"] for r in rows if "refused" in r]
if len(seen) < 2: raise SystemExit("중단: 2분 동안 타이머의 상태 결과가 %d번입니다. %s" % (len(seen), refused[-1:]))
codes = {a["code"] for a in seen[-1]["alarms"]}
if refused or codes - {"NO_BASE_BACKUP", "BASE_BACKUP_OLD"}: raise SystemExit("중단: 타이머 결과에 문제가 있습니다. 경보 %s, 거절 %s" % (sorted(codes), refused[-1:]))
print("ARCHIVING_OK 타이머 결과 %d번, 남은 경보 %s" % (len(seen), sorted(codes)))'
)
```

- 통과를 허용하는 경보는 둘뿐이다. `NO_BASE_BACKUP`은 처음 켰을 때 기준 백업이 아직 없어서, `BASE_BACKUP_OLD`는 나중에 이 블록을 다시 할 때 새 기준 백업을 아직 만들지 않아서 나온다. 둘 다 WAL이 도착하는지와 관계없고, 이어서 `NB-82a`를 하면 없어진다.
- 멈추면 타이머는 켜진 채로 남는다. 원인을 고치고 같은 블록을 다시 붙인다.

### NB-94 (PC3. 상태 보기)

```bash
( start || exit
ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"
"$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json status
echo NO_ALARM
)
```

종료 0은 경보 없음, 1은 경보, 2는 확인하지 못함이다. `gaps`는 WAL을 보관하지 못한 구간의 기록이다. 첫 파일과 마지막 파일, 끊기기 직전에 보관한 시각(`lastKeptAt`), 다시 보관한 시각(`keptAgainAt`)이 나온다. `keptAgainAt`이 `null`이면 아직 끊긴 상태다. 새 기준 백업이나 정리 뒤에도 기록은 남는다.

| 경보 | 뜻 | 할 일 |
|---|---|---|
| `DATA_DISK_LOW` | DB 디스크 여유가 한도의 두 배 아래. `critical`이면 한도 아래 | 공간을 만든다. 한도 아래에서는 DB를 살리려고 WAL 보관을 멈춘다 |
| `WAL_MISSING_AFTER_BACKUP` | 보관이 끊겼다. 끊긴 뒤 시각으로는 되돌릴 수 없다 | 새 기준 백업(`NB-82a`)을 만든다. 그 전까지 경보가 사라지지 않는다. **AC-11의 35일 연속 보존도 처음부터 다시 쌓는다** |
| `LAST_WAL_NOT_KEPT` | DB는 보관했다고 하나 파일이 없다 | 새 기준 백업을 만들고 보고한다 |
| `WAL_NOT_COLLECTED`, `WAL_NOT_OFF_SITE` | 10분 넘게 옮기지 못했다. 15분부터 `critical` | 타이머와 연결을 본다 |
| `OFF_SITE_UNAVAILABLE` | 복원 PC가 연결되지 않았다 | `sv-pitr-offsite.service`를 본다 |
| `ARCHIVE_COMMAND_FAILING`, `ARCHIVE_DISK_LOW` | 보관 명령 실패, 보관 디스크 부족 | WAL을 손으로 지우지 말고 보고한다 |
| `ARCHIVING_NOT_ON` | 보관이 꺼져 있다 | `NB-91`부터 다시 한다 |
| `BASE_BACKUP_FROM_ANOTHER_TIMELINE` | 기준 백업을 만든 뒤 DB가 복구돼 WAL의 갈래가 바뀌었다 | 새 기준 백업을 만든다 |
| `NO_BASE_BACKUP`, `BASE_BACKUP_OLD` | 기준 백업이 없거나 7일이 지났다 | `NB-82a`를 한다 |
| `PRUNE_UNFINISHED` | 정리가 중간에 끊겼다 | `NB-95`를 다시 붙인다 |

### NB-95 (PC3. 오래된 WAL 정리)

```bash
( start || exit
CONTAINER='<운영 PostgreSQL 컨테이너 이름>'
filled "$CONTAINER"; ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
tool prune
sure '위에 나온 개수만큼 PC3와 복원 PC의 오래된 WAL을 지웁니다. 되돌릴 수 없습니다.' "$CONTAINER" '보관 기간이 지난 WAL 정리' tool prune --apply
echo PRUNE_DONE
)
```

- **남길 기준 백업이 모두 `NB-82b`와 `NB-82c`(`delete`)를 통과한 뒤에 한다.** 도구는 복원 PC에 기준 백업이 있는지 알지 못한다. 새 백업이 PC3에만 있을 때 지우고 PC3를 잃으면 되돌릴 수 없다.
- `keepDays`일 전으로 돌아가는 데 필요한 기준 백업(그 시각보다 먼저 끝난 것 가운데 가장 새것)의 시작 WAL부터 모두 남긴다. 백업은 끝난 시각부터만 되돌릴 수 있기 때문이다. 끝난 시각은 WAL 보관 폴더의 `.backup` 파일에서 읽고, 읽지 못한 백업은 기준으로 쓰지 않는다. 그런 백업이 없으면 아무것도 지우지 않는다. `keepFrom`이 남기는 첫 파일이다. 기준 백업과 `backup_label`은 지우지 않는다. 자동으로 돌지 않는다.
- **AC-11의 35일 연속 보존을 재는 동안에는 `keepDays`가 7인 채로 이 블록을 쓰지 않는다.** 보관이 한 번이라도 끊기면(`WAL_MISSING_AFTER_BACKUP`) 새 기준 백업을 만들어도 35일은 처음부터 다시 쌓는다.
- 지운 WAL의 이름과 시각은 보관 폴더의 `.pruned-<시각>.json`에 남는다. 지우지 않는다.

### NB-96 (PC3. 끄기와 되돌리기)

```bash
( start || exit
CONTAINER='<운영 PostgreSQL 컨테이너 이름>' RESTART='<지금 DB를 재시작해 완전히 끄면 yes, 아니면 no>'
[[ $RESTART = no || $RESTART = yes ]] || { echo '중단: RESTART는 no 또는 yes입니다' >&2; exit 2; }
filled "$CONTAINER"; ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
args=(disable); [ $RESTART = no ] || args+=(--restart)
sure "WAL 보관을 끕니다. 끈 뒤의 시각으로는 되돌릴 수 없습니다. 지금 재시작: $RESTART" "$CONTAINER" '시점 복구 설정 되돌리기' tool "${args[@]}"
if [ $RESTART = yes ]; then sudo -v </dev/tty; sudo systemctl disable --now sv-pitr-collect.timer 2>/dev/null || true; sudo systemctl disable --now sv-pitr-offsite.service; fi
echo "DISABLE_DONE RESTART=$RESTART"
)
```

- 켠 뒤 아직 재시작하지 않았으면(`on-after-restart`) `RESTART=no`로 바로 원래대로 돌아간다.
- 이미 켜졌으면 `RESTART=no`는 `off-after-restart`가 된다. 다음 재시작까지 타이머는 켜 둔다. 재시작한 뒤 `RESTART=yes`로 한 번 더 붙여 정리한다.
- 이미 보관한 WAL과 기준 백업은 지우지 않는다.

### NB-97 (복원 PC. 별도 서버로 복구. `NB-T0`과 `NB-82c`의 `AFTER=keep` 다음)

```bash
( start || exit
TOOLS='<승인 SHA를 꺼낸 저장소 폴더>' PYTHON_BIN='<Python 3.11 이상>' KEY='<복구 식별 키 파일>' FAR_WAL='<NB-90a의 폴더>'
BASE='<NB-82c의 새 폴더>/data' WORK='<아직 없는 새 작업 폴더>' IMAGE='<sha256:으로 시작하는 원본 PG16 이미지 ID>'
TARGET='<targetTime. 시간대 포함. 가장 최근까지는 latest>' NAME='<새 컨테이너 이름>'
ready TOOLS PYTHON_BIN BASE FAR_WAL; : "${TOOLS:?}" "${PYTHON_BIN:?}" "${BASE:?}" "${FAR_WAL:?}"; files "$KEY"; filled "$WORK" "$IMAGE" "$TARGET" "$NAME"
[[ $WORK = /* && ! -e $WORK ]] || { echo '중단: 절대 경로의 새 작업 폴더가 아닙니다' >&2; exit 2; }
(umask 077; mkdir -- "$WORK"); tool() { "$PYTHON_BIN" -B "$TOOLS/tools/pitr_archive.py" "$@"; }
echo "작업 폴더 $WORK 컨테이너 $NAME"
tool unpack --source "$FAR_WAL" --identity "$KEY" --out "$WORK/wal"
(umask 077; tool recover --base "$BASE" --wal "$WORK/wal" --data "$WORK/data" --target-time "$TARGET" --image "$IMAGE" --name "$NAME" >"$WORK/recover.json") || { cat "$WORK/recover.json"; exit 2; }
cat "$WORK/recover.json"; echo "RECOVERED_OK $NAME 127.0.0.1:55433 $WORK/recover.json"
)
```

- 이 서버는 복원 PC 안에서만 닿고 운영 DB에는 접속하지 않는다. `target` 기록을 만든 뒤 쓴다.
- `databaseReadyAt`은 DB가 열린 시각이다. **서비스 확인까지 끝난 시각이 아니므로 RTO로 쓰지 않는다.**
- `the WAL does not reach the target time`이 나오면 장애 시각 뒤의 WAL이 아직 복원 PC에 없는 것이다. PC3에서 `NB-94`로 옮겨졌는지 본 뒤 새 `WORK`와 `NAME`으로 다시 한다.
- `missingBetween`이 0이 아니면 WAL 사이에 빈 구간이 있다. `latest`로 복구하면 그 앞에서 끝나고 오류가 나지 않으므로 `recoveredTo`를 꼭 확인한다.
- **실패하거나 중간에 끊겨도 평문이 남는다.** 그때도 `docker rm -f <NAME>`을 하고 `WORK`를 지운다. 이 블록은 자동으로 지우지 않는다.
- `WORK`와 `NB-82c`의 새 폴더에는 운영 DB의 평문이 있다. 증거를 모은 뒤 `docker rm -f <NAME>`을 하고 두 폴더를 지운다.

### NB-98a (PC3. AC-11 보관 원본. `NB-T0`, `NB-T1` 다음)

```bash
( start || exit
TOOL='<검토된 pitr_records.py>' PIN='<검토자가 준 SHA-256>'
files "$TOOL"; ready REPO PYTHON_BIN PRIVATE; : "${REPO:?}" "${PYTHON_BIN:?}" "${PRIVATE:?}"; echo "$PIN  $TOOL" | sha256sum -c
out="$(mktemp -d "$PRIVATE/ac11-pitr.XXXXXX")"; cd -P -- "$REPO"
"$PYTHON_BIN" -B "$TOOL" capture --config /etc/saintvision/pitr.json --out "$out/capture.json"
"$PYTHON_BIN" -I -c 'import json, sys; r = json.load(open(sys.argv[1])); print("CAPTURE_OK WAL", len(r["wal"]), "삭제", len(r["pruned"]), "finishedAt=" + (r["wal"][-1]["closedAt"] if r["wal"] else "없음"))' "$out/capture.json"
echo "저장: $out/capture.json"
)
```

### NB-98b (복원 PC. AC-11 장비 밖 사본의 해시. `NB-T0` 다음)

```bash
( start || exit
TOOLS='<승인 SHA를 꺼낸 저장소 폴더>' PYTHON_BIN='<Python 3.11 이상>' TOOL='<검토된 pitr_records.py>' PIN='<검토자가 준 SHA-256>'
KEY='<복구 식별 키 파일>' FAR_WAL='<NB-90a의 폴더>' WORK='<아직 없는 새 작업 폴더>' OUT='<아직 없는 copies.json 경로>'
ready TOOLS PYTHON_BIN FAR_WAL; : "${TOOLS:?}" "${PYTHON_BIN:?}" "${FAR_WAL:?}"; files "$TOOL" "$KEY"; filled "$OUT"; echo "$PIN  $TOOL" | sha256sum -c
[[ $WORK = /* && ! -e $WORK && $OUT = /* && ! -e $OUT ]] || { echo '중단: 새 경로가 아닙니다' >&2; exit 2; }
cd -P -- "$TOOLS"; trap 'rc=$?; trap "" INT TERM HUP; rm -rf -- "$WORK" || { echo "확인: 운영 WAL의 평문이 남았습니다. 직접 지우세요: $WORK"; [ $rc != 0 ] || rc=3; }; echo "종료 코드 $rc"; exit $rc' EXIT; trap 'exit 130' INT TERM HUP
(umask 077; mkdir -- "$WORK")
"$PYTHON_BIN" -B tools/pitr_archive.py unpack --source "$FAR_WAL" --identity "$KEY" --out "$WORK/wal"
"$PYTHON_BIN" -B "$TOOL" copies --wal "$WORK/wal" --out "$OUT"
echo "COPIES_OK $OUT"
)
```

- `NB-98a`를 먼저 하고, 마지막 WAL이 복원 PC에 도착한 뒤(`NB-94`의 `notOffSite`가 0) `NB-98b`를 한다.
- 수집 목록의 `finishedAt`은 `NB-98a`가 보여 준 시각과 같아야 한다. 다르면 변환 결과가 `INCOMPLETE`다. `NB-98a`는 마지막 복구의 서비스 확인이 끝나고 그 뒤의 WAL 파일이 닫힌 다음에 한다.
- 변환은 `NB-87`의 `pitr_records.py convert … --ready service`로 한다. 폴더 모양은 도구 첫머리에 있다. 하지 않은 것은 비워 두면 `missing.json`에 나온다. 손으로 채우지 않는다.
- **운영 DB에 세 가지 장애를 일으키는 블록은 없다.** 승인된 절차가 없기 때문이다. 일회용 환경에서만 시험했다.

## 다른 문서에 넣을 값

| 자리 | 값 |
|---|---|
| `--pitr-archive` | 설정 파일의 `archive` |
| `--pitr-backups` | 설정 파일의 `backups` |
| `INV_PITR_DSN` | 운영 DB의 설정을 읽는 접속. **전용 읽기 계정은 저장소에서 찾지 못했다.** 특별한 권한이 없는 로그인 계정이면 충분한 것을 시험에서 확인했다. 새로 만들지 여부는 소유자가 정한다 |
| `15b`의 복원 | `NB-82c`(`keep`) 다음 `NB-97` |

## 확인하지 못한 것

- PC3의 실제 WAL 양, DB 크기, 재시작 시간. `NB-91`과 `NB-92`가 현장에서 잰다.
- 실제로 떨어진 두 PC. 시험은 한 실행기에서 다른 디스크와 `sshfs` 연결로 했다.
- 전원을 끄는 재부팅. 시험은 DB 강제 종료와 Docker 재시작까지 했다.
- 서비스 전체가 되살아나는 시간(RTO).
