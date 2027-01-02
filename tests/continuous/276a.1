( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: 이 PC의 root 창에서 NB-T0부터 붙입니다' >&2; exit 2; }
PC='<PC1, PC2, PC3, PC4 중 이 PC>'
OLD='<PC3이면 NB-230의 look이 보인 옛 DB의 컨테이너 번호 64자. 다른 PC면 ->'
BYTES='<PC4이면 PC3이 낸 OLD_DB_BYTES의 숫자. 다른 PC면 ->'
case "$PC" in
  PC3) [[ $OLD =~ ^[0-9a-f]{64}$ && $BYTES = - ]];;
  PC4) [[ $OLD = - && $BYTES =~ ^[1-9][0-9]{5,13}$ ]];;
  PC1|PC2) [[ $OLD = - && $BYTES = - ]];;
  *) false;;
esac || { echo '중단: PC와 그 PC의 두 값을 확인하세요' >&2; exit 2; }
SYNC="$(timedatectl show -p NTPSynchronized --value)" && AUTO="$(timedatectl show -p NTP --value)" || { echo '중단: 시각 맞춤 상태를 읽지 못했습니다' >&2; exit 2; }
[ "$SYNC $AUTO" = 'yes yes' ] || { echo "중단: 시각이 자동으로 맞춰지고 있지 않습니다(맞음 $SYNC, 자동 $AUTO). 옛 서버를 멈추지 않습니다" >&2; exit 3; }
ROOT="$(docker info -f '{{.DockerRootDir}}')" && [[ $ROOT = /* ]] || { echo '중단: Docker를 읽지 못했습니다' >&2; exit 2; }
GIB=$((1 << 30)); WORK=/root; WANT=$((5 * GIB))
if [ "$PC" = PC3 ]; then
  # 자료 폴더는 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 가장 가까운 연결을 따라 이 PC의 폴더로 바꿈. 같은 기록이 그 폴더에 있어야 받음
  SEEN="$(docker exec -u postgres "$OLD" cat /proc/1/cwd/postmaster.pid)" && MOUNTS="$(docker inspect --type container --format '{{range .Mounts}}{{.Destination}}|{{.Source}}{{println}}{{end}}' "$OLD")" || { echo '중단: 그 번호의 컨테이너에서 DB의 기록을 읽지 못했습니다' >&2; exit 2; }
  mapfile -t ROW <<<"$SEEN"; [[ ${#ROW[@]} = 8 && ${ROW[0]} = 1 && ${ROW[1]} = /* && ${ROW[3]} =~ ^[1-9][0-9]{1,4}$ && ${ROW[4]} =~ ^/[A-Za-z0-9._/-]+$ && ${ROW[7]} =~ ^ready\ *$ ]] || { echo '중단: 옛 DB의 기록이 온전하지 않거나 DB가 아직 준비되지 않았습니다' >&2; exit 2; }
  IN="${ROW[1]}"; DATA=''; NEAR=''
  while IFS='|' read -r to from; do [[ -n $to && $IN/ = "$to"/* && ${#to} -gt ${#NEAR} ]] || continue; NEAR="$to"; DATA="$from${IN#"$to"}"; done <<<"$MOUNTS"
  [[ $DATA = /* && -f $DATA/PG_VERSION ]] && HERE="$(cat -- "$DATA/postmaster.pid")" && [ "$HERE" = "$SEEN" ] || { echo '중단: 그 번호의 컨테이너에서 DB 폴더를 찾지 못했습니다' >&2; exit 2; }
  for n in 1 2 3 4 5; do  # 켜져 있는 DB라 읽는 사이에 파일이 없어지면 du가 실패함. 실패한 값은 쓰지 않고 다시 잼
    BYTES="$(du -sxB1 -- "$DATA" 2>/dev/null)" && { BYTES="${BYTES%%[!0-9]*}"; break; }; BYTES=''; sleep 1
  done
  [[ $BYTES =~ ^[1-9][0-9]{5,13}$ ]] || { echo '중단: 옛 DB의 크기를 다섯 번 재도 읽지 못했습니다' >&2; exit 2; }
  echo "OLD_DB_BYTES $BYTES"; WANT=$((6 * BYTES + 15 * GIB))
elif [ "$PC" = PC4 ]; then WORK=/home; WANT=$((4 * BYTES + 10 * GIB)); fi
for at in "$ROOT" "$WORK"; do
  FREE="$(df -B1 --output=avail -- "$at" | tail -n 1 | tr -d ' ')" && [[ $FREE =~ ^[0-9]{1,17}$ ]] || { echo "중단: 빈 공간을 읽지 못했습니다: $at" >&2; exit 2; }
  echo "빈 공간 $at $((FREE / GIB))GiB, 필요 $(((WANT + GIB - 1) / GIB))GiB"
  [ "$FREE" -ge "$WANT" ] || { echo '중단: 빈 공간이 모자랍니다. 옛 서버를 멈추지 않습니다' >&2; exit 3; }
done
echo "BEFORE_STOP_OK $PC $(date -u +%Y-%m-%dT%H:%M:%SZ)"
)
