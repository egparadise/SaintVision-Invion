( start || exit
ENV_FILE='<이전 판 환경 파일. S0의 NB-184가 만든 보완본이 있으면 그 파일의 절대 경로>'
STEP='<stop 또는 check>'
MIGRATED='<DB 이전 전이면 no, 이전 뒤면 yes>'
CONFIRMED='<위 세 가지를 모두 확인했으면 YES>'
case "$STEP" in stop|check) ;; *) echo '중단: STEP에는 stop 또는 check만 적습니다' >&2; exit 2;; esac
case "$MIGRATED" in no) want_rev=0074_device_withdrawal;; yes) want_rev=0091_single_operator_approval;; *) echo '중단: MIGRATED에는 no 또는 yes만 적습니다' >&2; exit 2;; esac
[ "$CONFIRMED" = YES ] || { echo '중단: 세 가지를 먼저 확인하세요' >&2; exit 2; }
files "$ENV_FILE"; cd "${REPO:?}"; readenv "$ENV_FILE" STEP MIGRATED want_rev
compose() { docker compose --project-name "${INV_RELEASE_COMPOSE_PROJECT:?}" -f docker-compose.prod.yml "$@"; }
q() { docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "$1"; }
up() { local names; names="$(docker ps --format '{{.Names}}')" || { echo '중단: 켜진 컨테이너를 조회하지 못했습니다' >&2; exit 2; }; grep -Fxq "saintvision-$1" <<<"$names"; }
left() {
  echo "중단: $1" >&2
  if [ "$MIGRATED" = yes ]; then echo 'DB 이전 뒤입니다. 아무것도 켜지 말고 정지한 채 01b-1 되돌리기 공식 명령만 따릅니다' >&2
  elif up worker; then echo 'DB 이전 전이고 worker가 켜져 있습니다. 정리를 기다린 뒤 다시 붙입니다' >&2
  else echo 'worker가 이미 멈춰 저절로 정리되지 않습니다. 기다리지 말고 정지한 채 보고합니다' >&2; fi
  exit 3
}
pending() {
  local n
  n="$(q "SELECT concat_ws(' ', (SELECT count(*) FROM inv.resource_leases WHERE released_at IS NULL), (SELECT count(*) FROM inv.execution_deliveries WHERE phase IN ('queued','uncertain')), (SELECT coalesce(string_agg(state || '=' || n, ' ' ORDER BY state), 'none') FROM (SELECT state, count(*) AS n FROM inv.runs WHERE state NOT IN ('succeeded','failed','cancelled') GROUP BY state) s))")"
  [[ $n =~ ^[0-9]+\ [0-9]+\ [a-z] ]] || { echo '중단: DB에서 상태를 읽지 못했습니다. 정지한 것은 그대로 둡니다' >&2; exit 2; }
  echo "임대, 전달, 끝나지 않은 실행 순서: $n"
  [[ $n = '0 0 '* ]] || left '임대나 전달이 남았습니다'
  [ "$n" = '0 0 awaiting_approval=1 draft=3' ] || left '끝나지 않은 실행이 초안 3건, 승인 대기 1건이 아닙니다'
}
noloop() {
  local rc=0
  pgrep -f 'lan_pilot([.]py)? (.* )?observe( |$)' >/dev/null || rc=$?
  case "$rc" in 1) ;; 0) echo '중단: LAN 관찰 루프가 돌고 있습니다. 루프와 재시작 등록을 먼저 끕니다' >&2; exit 2;; *) echo '중단: LAN 관찰 루프를 확인하지 못했습니다' >&2; exit 2;; esac
}
units() {
  local u k load active file
  for u in sv-alarm-check sv-upload-maintain sv-upload-writer; do for k in timer service; do
    load="$(systemctl show -p LoadState --value "$u.$k")" || { echo "중단: $u.$k 설치 여부를 조회하지 못했습니다" >&2; exit 2; }
    case "$load" in
      not-found) echo "미설치: $u.$k"; continue;;
      loaded|masked) ;;
      *) echo "중단: $u.$k 설치 여부를 알 수 없습니다: $load" >&2; exit 2;;
    esac
    if [ "$1" = stop ]; then
      if [ "$k" = timer ]; then sudo -n systemctl disable --now "$u.$k"; else sudo -n systemctl stop "$u.$k"; fi
      continue
    fi
    active="$(systemctl show -p ActiveState --value "$u.$k")"; file="$(systemctl show -p UnitFileState --value "$u.$k")"
    case "$active" in inactive|failed) ;; *) echo "중단: $u.$k 상태=$active" >&2; exit 1;; esac
    case "$k:$file" in timer:disabled|timer:masked|service:disabled|service:masked|service:static) echo "꺼짐: $u.$k $file";; *) echo "중단: $u.$k 재기동 등록=$file" >&2; exit 1;; esac
  done; done
}
rev="$(q 'SELECT version_num FROM public.alembic_version')" || { echo '중단: DB에 접속하지 못했습니다. 이 블록은 아무것도 멈추지 않았습니다' >&2; exit 2; }
[ "$rev" = "$want_rev" ] || { echo "중단: DB 판 $rev가 MIGRATED=$MIGRATED와 맞지 않습니다. 이 블록은 아무것도 멈추지 않았습니다" >&2; exit 2; }
noloop
if [ "$STEP" = stop ]; then compose stop control-plane; fi
if up control-plane; then echo '중단: saintvision-control-plane이 아직 켜져 있습니다' >&2; exit 1; fi
pending
if [ "$STEP" = stop ]; then compose stop worker observer; units stop; fi
units check
for c in control-plane worker observer; do if up "$c"; then echo "중단: saintvision-$c가 아직 켜져 있습니다" >&2; exit 1; fi; done
for c in postgres minio; do up "$c" || { echo "중단: saintvision-$c가 꺼져 있습니다" >&2; exit 1; }; done
noloop
other="$(q "SELECT count(*) FROM pg_stat_activity WHERE datname='saintvision' AND backend_type='client backend' AND pid<>pg_backend_pid()")"
[ "$other" = 0 ] || { echo "중단: 다른 DB 접속이 $other개 남았습니다. 정지한 채 무엇인지 찾습니다" >&2; exit 4; }
pending
echo "WRITERS_STOPPED_OK step=$STEP migrated=$MIGRATED $(date -u +%FT%TZ)"
)
