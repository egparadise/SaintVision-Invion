( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look, stop, db, back 가운데 하나>'
PIN='<look이 낸 OLD_STACK_PIN의 64자. 나머지는 none>'
API='<옛 API의 전체 번호 64자>'
OBSERVER='<옛 관측 프로그램의 전체 번호 64자>'
SCREENS='<옛 화면 네 개의 전체 번호. 한 칸 띄움>'
DB='<옛 DB의 전체 번호 64자>'
LOGIN='<로그인 서버의 전체 번호 64자. 멈추지 않음>'
DB_NAME='<옛 DB 이름>'
DB_USER='<옛 DB 관리자 이름>'
FOLDERS='<옛 API의 working, objects, restore 폴더의 PC3 절대 경로 셋. 이 순서로 한 칸 띄움>'
[[ $STEP =~ ^(look|stop|db|back)$ && $PIN =~ ^(none|[0-9a-f]{64})$ && "$API $OBSERVER $SCREENS $DB $LOGIN" =~ ^[0-9a-f]{64}(\ [0-9a-f]{64}){7}$ && $DB_NAME =~ ^[A-Za-z_][A-Za-z0-9_]*$ && $DB_USER =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo '중단: 값의 형식이나 번호의 개수를 고치세요' >&2; exit 2; }
[ "$(tr ' ' '\n' <<<"$API $OBSERVER $SCREENS $DB $LOGIN" | sort -u | grep -c .)" = 8 ] || { echo '중단: 같은 번호가 두 번 있습니다' >&2; exit 2; }
W=/var/lib/sv-old-stack; R="$W/record"; OFF="$SCREENS $API $OBSERVER"; read -ra DIRS <<<"$FOLDERS"; [ "${#DIRS[@]}" = 3 ] || { echo '중단: 폴더는 셋이어야 합니다' >&2; exit 2; }
dirs() { local i d r x; for i in 0 1 2; do d="${DIRS[i]}"; r="$(readlink -e -- "$d")" && x="$(stat -Lc %d:%i -- "$d")" && [ -n "$r" ] || { echo "중단: 폴더를 읽지 못했습니다: $d" >&2; return 2; }; echo "DIR|$(cut -d' ' -f$((i+1)) <<<'working objects restore')|$d|$r|$x"; done; } # 맡은 일, 적은 경로, 실제 경로, 장치와 색인
have() { local l; l="$(docker ps "$2" --no-trunc --filter "name=^/$1\$" --format '{{.ID}}')" || { echo '중단: Docker를 읽지 못했습니다' >&2; exit 2; }; [ -n "$l" ] && case " $OFF $DB " in *" $l "*) false;; esac; } # 옛것이 아닌 그 이름의 컨테이너
row() { docker inspect --type container --format '{{.Id}}|{{.Image}}|{{.State.Running}}|{{.HostConfig.RestartPolicy.Name}}:{{.HostConfig.RestartPolicy.MaximumRetryCount}}' "$1"; }
name() { docker inspect --type container --format '{{.Name}}' "$1"; }
way() { # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄. 새 DB는 그대로 둠
  local s p live; AT=(); s="$(docker inspect --type container --format '{{.Name}}' "$1")" || return 2; [ "$s" != /saintvision-postgres ] || return 0
  s="$(docker exec -u postgres "$1" cat /proc/1/cwd/postmaster.pid)" && mapfile -t p <<<"$s" && [[ ${#p[@]} = 8 && ${p[0]} = 1 && ${p[3]} =~ ^[1-9][0-9]{1,4}$ && ${p[4]} =~ ^/[A-Za-z0-9._/-]+$ && ${p[7]} =~ ^ready\ *$ ]] || { echo '중단: 옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다' >&2; return 2; }
  AT=(-h "${p[4]}" -p "${p[3]}")
  live="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$1" psql "${AT[@]}" -XAtw -v ON_ERROR_STOP=1 -U "$2" -d "$3" -c "SELECT pg_read_file('postmaster.pid')")" && [ "$live" = "$s" ] || { echo '중단: 답하는 DB가 이 컨테이너의 DB가 아닙니다' >&2; return 2; }; }
q() { local AT; way "$DB" "$DB_USER" "$DB_NAME" || return; docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$DB" psql "${AT[@]}" -U "$DB_USER" -d "$DB_NAME" -X -v ON_ERROR_STOP=1 -Atc "$1"; }
MARK="SELECT (SELECT version_num FROM public.alembic_version)||' '||(SELECT epoch FROM inv.control_epoch WHERE singleton)"
login() { docker inspect --type container --format '{{.Id}} {{.State.Running}} {{.State.StartedAt}}' "$LOGIN"; }
empty() { local d n src ok s; src="$(docker inspect --type container --format '{{range .Mounts}}{{println .Source}}{{end}}' "$API")"
  for d in "${DIRS[@]}"; do [[ $d = /* && -d $d && ! -L $d ]] || { echo "중단: 폴더가 아닙니다: $d" >&2; return 2; }
    ok=0; while IFS= read -r s; do [ -n "$s" ] || continue; [[ $d/ != "$s"/* ]] || ok=1; done <<<"$src"; [ $ok = 1 ] || { echo "중단: 옛 API가 쓰는 폴더가 아닙니다: $d" >&2; return 2; }
    n="$(find "$d" -mindepth 1 -printf x)" || { echo "중단: 폴더를 읽지 못했습니다: $d" >&2; return 2; }; n="${#n}"; [ "$n" = 0 ] || { echo "중단: 비어 있지 않습니다($n개): $d. 지우지 말고 알립니다" >&2; return 3; }; done; }
keep() { local t; t="$(mktemp "$W/.$1.XXXXXX")"; cat >"$t"
  if [ -e "$W/$1" ]; then cmp -s -- "$t" "$W/$1" || { rm -f -- "$t"; echo "중단: 앞서 남긴 $W/$1과 다릅니다. 지우지 말고 알립니다" >&2; return 3; }; rm -f -- "$t"
  else sync -- "$t"; mv -nT -- "$t" "$W/$1"; [ ! -e "$t" ] || return 2; sync -- "$W"; fi; echo "$2 $(sha256sum <"$W/$1" | cut -c1-64)"; }
L0="$(login)"; [[ $L0 = "$LOGIN true "* ]] || { echo '중단: 로그인 서버가 켜져 있지 않습니다' >&2; exit 3; }
if [ "$STEP" != back ]; then D3="$(dirs)"; for k in 4 5; do [ "$(cut -d'|' -f$k <<<"$D3" | sort -u | wc -l)" = 3 ] || { echo '중단: 세 폴더 가운데 둘이 같은 폴더입니다' >&2; exit 2; }; done; fi
if [ "$STEP" = look ] || { [ "$STEP" = stop ] && [ ! -e "$R" ]; }; then
  NOW=''; for id in $OFF $DB; do r="$(row "$id")"; NOW+="$r"$'\n'; echo "  $(name "$id") $(cut -d'|' -f3,4 <<<"$r")"; done
  ! cut -d'|' -f3 <<<"${NOW%$'\n'}" | grep -qvx true || { echo '중단: 이미 꺼져 있는 것이 있습니다. 까닭을 먼저 알립니다' >&2; exit 3; }
  ON="$(docker ps -q --no-trunc)" && [ -n "$ON" ] || { echo '중단: 켜진 컨테이너의 목록을 읽지 못했습니다' >&2; exit 2; }
  for id in $ON; do case " $OFF $DB $LOGIN " in *" $id "*) ;; *) p="$(docker inspect --type container --format '{{.Path}}' "$id")"; [ "${p##*/}" = inv-node ] || { echo "중단: 목록에 없는 컨테이너가 켜져 있습니다: $(name "$id")" >&2; exit 3; };; esac; done
  empty; BEFORE="$(q "$MARK")"; [[ $BEFORE =~ ^[0-9a-z_]+\ [0-9a-f-]{36}$ ]] || { echo '중단: DB의 판과 세대를 읽지 못했습니다' >&2; exit 2; }
  SUM="$(printf '%s%s %s\n%s\n' "$NOW" "$BEFORE" "$LOGIN" "$D3" | sha256sum | cut -d' ' -f1)"
  [ "$STEP" = stop ] || { echo "DB_REVISION ${BEFORE% *}"; echo "OLD_STACK_PIN $SUM"; exit 0; }
  [ "$SUM" = "$PIN" ] || { echo '중단: look 뒤에 달라졌습니다. look부터 다시 합니다' >&2; exit 3; }
  sure '옛 화면과 API를 멈춥니다. 새 서버를 켤 때까지 옛 화면과 새 화면을 모두 쓸 수 없습니다' "$(hostname)" 'DB를 새 서버로 옮기기 시작' true
  install -d -o root -g root -m 0700 -- "$W"; T="$(mktemp "$W/.record.XXXXXX")"; printf '%sMARK|%s\n%s\n' "$NOW" "$BEFORE" "$D3" >"$T"; sync -- "$T"; mv -nT -- "$T" "$R"; [ ! -e "$T" ] || exit 2; sync -- "$W"
fi
files "$R"; [ "$(head -7 "$R" | cut -d'|' -f1 | sort)" = "$(tr ' ' '\n' <<<"$OFF $DB" | sort)" ] || { echo '중단: 적어 둔 번호와 입력한 번호가 다릅니다' >&2; exit 3; }
WAS="$(sed -n 's/^MARK|//p' "$R")"
[ "$STEP" = back ] || [ "$(grep '^DIR|' "$R")" = "$D3" ] || { echo '중단: 세 폴더나 그 순서가 적어 둔 것과 다릅니다. 지우지 말고 알립니다' >&2; exit 3; }
off() { docker update --restart no "$1" >/dev/null; docker stop -t "$2" "$1" >/dev/null; [[ $(row "$1") =~ \|false\|(no)?:0$ ]] || { echo "중단: 멈추지 않았습니다: $(name "$1")" >&2; return 3; }; }
case "$STEP" in
stop) for id in $OFF; do off "$id" 60; done; empty; [ -e "$W/stopped-at" ] || (umask 077; date +%s >"$W/stopped-at")
  for i in 1 2 3 4 5 6 7 8 9 10; do N="$(q "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND backend_type='client backend' AND pid<>pg_backend_pid()")"; [ "$N" != 0 ] || break; sleep 1; done
  [ "$N" = 0 ] || { q "SELECT '  남은 접속: '||COALESCE(NULLIF(application_name,''),'이름 없음')||', '||COALESCE(state,'?')||', 지금 일을 시작한 지 '||COALESCE(floor(extract(epoch FROM clock_timestamp()-query_start))::text,'?')||'초' FROM pg_stat_activity WHERE datname=current_database() AND backend_type='client backend' AND pid<>pg_backend_pid()" >&2; echo "중단: 아직 DB에 붙은 프로그램이 $N개 있습니다. 덤프를 만들지 않습니다" >&2
    M=$(( ($(date +%s) - $(cat "$W/stopped-at")) / 60 )); [ "$M" -lt 30 ] && echo "  멈춘 지 $M분. 30분까지 기다렸다가 stop을 다시 붙입니다" >&2 || echo "  멈춘 지 $M분. 30분이 지났습니다. 더 기다리지 말고 back으로 옛 서버를 켠 뒤 알립니다" >&2; exit 3; }
  [ "$(q "$MARK")" = "$WAS" ] || { echo '중단: DB의 판이나 세대가 달라졌습니다' >&2; exit 3; }
  { echo 'OLD_FOLDERS_EMPTY|1'; echo "API|$API"; echo "MARK|$WAS"; for d in "${DIRS[@]}"; do echo "FOLDER|$d|$(stat -c %d:%i -- "$d")"; done; } | keep folders-empty OLD_FOLDERS_SHA; WORD=OLD_STACK_STOPPED;;
db) for id in $OFF; do [[ $(row "$id") =~ \|false\|(no)?:0$ ]] || { echo '중단: 옛 프로그램이 아직 켜져 있습니다' >&2; exit 3; }; done
  off "$DB" 120; [ "$(docker inspect --type container --format '{{.State.ExitCode}}' "$DB")" = 0 ] || { echo '중단: 옛 DB가 깨끗이 꺼지지 않았습니다. 켜지 말고 알립니다' >&2; exit 3; }; WORD=OLD_DB_STOPPED;;
back) for n in saintvision-control-plane saintvision-worker saintvision-observer; do ! have "$n" -a || { echo '중단: 새 서버를 만든 적이 있습니다. 이 길로 돌아가지 않고 알립니다' >&2; exit 3; }; done
  for n in saintvision-postgres saintvision-minio; do ! have "$n" -q || { echo "중단: $n이 아직 켜져 있습니다. docker stop으로 멈춘 뒤 다시 붙입니다. 지우지 않습니다" >&2; exit 3; }; done
  sure '옛 서버로 되돌림' "$(hostname)" '새 서버를 켜기 전에 그만둠' true
  on() { local p; p="$(sed -n "s/^$1|[^|]*|[^|]*|//p" "$R")"; p="${p%:0}"; docker update --restart "${p:-no}" "$1" >/dev/null; docker start "$1" >/dev/null; }
  on "$DB"; for i in $(seq 60); do [ "$(q 'SELECT 1' 2>/dev/null)" != 1 ] || break; sleep 1; done
  [ "$(q "$MARK")" = "$WAS" ] || { echo '중단: 옛 DB의 판이나 세대가 적어 둔 값과 다릅니다. 나머지는 켜지 않았습니다' >&2; exit 3; }
  for id in $OBSERVER $API $SCREENS; do on "$id"; done; sleep 5
  for id in $OFF $DB; do [ "$(row "$id")" = "$(grep "^$id|" "$R")" ] || { echo "중단: 적어 둔 상태와 다릅니다: $(name "$id")" >&2; exit 3; }; done
  S="$(date +%s)"; for f in folders-empty new-folders; do [ ! -e "$W/$f" ] || mv -nT -- "$W/$f" "$W/$f.back-$S"; [ ! -e "$W/$f" ] || exit 3; done
  rm -f -- "$W/stopped-at"; mv -nT -- "$R" "$R.back-$(date +%s)"; [ ! -e "$R" ] || exit 3; WORD=OLD_STACK_RESTORED;;
esac
[ "$(login)" = "$L0" ] || { echo '중단: 로그인 서버가 그사이 달라졌습니다' >&2; exit 3; }
echo "$WORD $(date -u +%FT%TZ)"
)
