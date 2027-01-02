( start || exit
CONTAINER='<지금 쓰는 운영 PostgreSQL 컨테이너 이름>' EVERY='<기준 백업을 며칠마다 만드는지. 예: 7>' FLOOR='<설정 파일에 적을 minFreeGiB. 정수>'
WAL_AT='<PC3의 WAL 보관 폴더를 둘 자리. 이미 있는 폴더>' BASE_AT='<PC3의 기준 백업 폴더를 둘 자리. 이미 있는 폴더>'
filled "$CONTAINER"; [[ $EVERY =~ ^[1-9][0-9]?$ && $FLOOR =~ ^[1-9][0-9]{0,3}$ ]] || { echo '중단: 며칠마다인지와 minFreeGiB를 숫자로 적으세요' >&2; exit 2; }
for d in "$WAL_AT" "$BASE_AT"; do [[ $d = /* && -d $d && "$(realpath -e -- "$d")" = "$d" ]] || { echo "중단: 이미 있는 폴더의 바른 절대 경로가 아닙니다: $d" >&2; exit 2; }; done
bad() { echo "중단: $1 읽지 못했습니다" >&2; exit 2; }
way() { # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄. 새 DB는 그대로 둠
  local s p live; AT=(); s="$(docker inspect --type container --format '{{.Name}}' "$1")" || return 2; [ "$s" != /saintvision-postgres ] || return 0
  s="$(docker exec -u postgres "$1" cat /proc/1/cwd/postmaster.pid)" && mapfile -t p <<<"$s" && [[ ${#p[@]} = 8 && ${p[0]} = 1 && ${p[3]} =~ ^[1-9][0-9]{1,4}$ && ${p[4]} =~ ^/[A-Za-z0-9._/-]+$ && ${p[7]} =~ ^ready\ *$ ]] || { echo '중단: 옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다' >&2; return 2; }
  AT=(-h "${p[4]}" -p "${p[3]}")
  live="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$1" psql "${AT[@]}" -XAtw -v ON_ERROR_STOP=1 -U "$2" -d "$3" -c "SELECT pg_read_file('postmaster.pid')")" && [ "$live" = "$s" ] || { echo '중단: 답하는 DB가 이 컨테이너의 DB가 아닙니다' >&2; return 2; }; }
way "$CONTAINER" postgres postgres
ROW="$(docker exec -i -u postgres "$CONTAINER" psql "${AT[@]}" -X -qAt -F ' ' -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
SELECT coalesce(floor(extract(epoch FROM clock_timestamp()-stats_reset)),0)::bigint, CASE WHEN clock_timestamp()-stats_reset >= interval '1 day' THEN ceil(wal_bytes/extract(epoch FROM clock_timestamp()-stats_reset)*86400)::bigint ELSE 0 END,
  pg_size_bytes(current_setting('wal_segment_size')), (SELECT sum(pg_database_size(oid)) FROM pg_database)::bigint, current_setting('data_directory') FROM pg_stat_wal;
SQL
)" || bad 'DB의 통계를'
read -r AGE WRITTEN SEGMENT CLUSTER DATA <<<"$ROW"
inside() { docker exec -u postgres "$CONTAINER" sh -c "$1" sh "$DATA"; }
FOLDER="$(inside 'for i in 1 2 3 4 5; do v=$(du -sk "$1" 2>/dev/null) && { echo "${v%%[!0-9]*}"; exit 0; }; sleep 1; done; exit 1')" || bad 'DB 폴더의 크기를 다섯 번'  # 재는 동안 파일이 사라지면 du가 실패하므로 다시 잼
DBFREE="$(inside 'df -Pk "$1" | tail -n 1 | tr -s " " | cut -d " " -f4')" && DBDISK="$(inside 'stat -f -c "%i %T" "$1"')" || bad 'DB 폴더를'
free() { df -B1 --output=avail -- "$1" | tail -n 1 | tr -d ' '; }
WALFREE="$(free "$WAL_AT")" && BASEFREE="$(free "$BASE_AT")" && WALDISK="$(stat -f -c '%i %T' -- "$WAL_AT")" && BASEDISK="$(stat -f -c '%i %T' -- "$BASE_AT")" || bad '보관 폴더의 디스크를'
for v in "$AGE" "$WRITTEN" "$SEGMENT" "$CLUSTER" "$FOLDER" "$DBFREE" "$WALFREE" "$BASEFREE"; do [[ $v =~ ^(0|[1-9][0-9]{0,16})$ ]] || bad '크기를 숫자로'; done
[[ $SEGMENT -gt 0 && $CLUSTER -gt 0 && $FOLDER -gt 0 ]] || bad '크기를'
for v in "$DBDISK" "$WALDISK" "$BASEDISK"; do [[ $v =~ ^[0-9a-f]+\ [^\ ] ]] || bad '디스크 번호를'; [[ $v != *' btrfs' && $v != *' zfs' ]] || { echo '중단: btrfs와 zfs는 같은 공간을 나눠 쓰는지 이 블록이 가리지 못합니다' >&2; exit 2; }; done
gib() { awk -v n="$1" 'BEGIN { printf "%.2fGiB", n / 1073741824 }'; }
SHORT=0; judge() { local word=충분; [ "$2" -gt "$3" ] || { word="부족 $(gib $(($3 - $2)))"; SHORT=1; }; echo "$1 실제 여유 $(gib "$2") 필요 $(gib "$3") $word"; }
SPAN=$((14 + EVERY)) COPIES=$(((14 + EVERY + EVERY - 1) / EVERY)) KIND=full                # 14일 보관
[ "$AGE" -ge 86400 ] || KIND=least
WAL=$(((WRITTEN + 288 * SEGMENT) * SPAN + CLUSTER)) BASE=$((FOLDER * 1024 * COPIES)) KEEP=$((FLOOR * 2147483648))  # 288: 300초마다 파일 하나
up() { echo $((($1 * 6 + 4) / 5)); }                                                       # 여유 20%
declare -A NAME ROOM WANT; ORDER=()
put() { local k=$((16#${3%% *})); [ -n "${NAME[$k]-}" ] || { ORDER+=("$k"); ROOM[$k]=$2; WANT[$k]=0; }; NAME[$k]="${NAME[$k]:+${NAME[$k]} + }$1"; WANT[$k]=$((${WANT[$k]} + $4)); [ "$2" -ge "${ROOM[$k]}" ] || ROOM[$k]=$2; }
put DB $((DBFREE * 1024)) "$DBDISK" $((KEEP + $(up "$CLUSTER"))); put 'WAL 보관' "$WALFREE" "$WALDISK" "$(up "$WAL")"; put '기준 백업' "$BASEFREE" "$BASEDISK" "$(up "$BASE")"
for k in "${ORDER[@]}"; do judge "PC3 ${NAME[$k]} 디스크" "${ROOM[$k]}" "${WANT[$k]}"; done  # 같은 디스크에 두는 것은 필요량을 더해 한 번만 견줌
echo "FAR_NEED=$KIND:$(up "$WAL")"
[ $KIND = least ] || echo "OLD_DAILY=$WRITTEN"
[ $SHORT = 0 ] || { echo 'PREP_CAPACITY_SHORT PC3' >&2; exit 3; }
[ $KIND = full ] || { echo "PREP_CAPACITY_UNMEASURED 통계가 $((AGE / 3600))시간째라 쓰기량을 뺀 최소치만 보았습니다. 통과가 아닙니다" >&2; exit 4; }
echo 'PREP_CAPACITY_OK PC3'
)
