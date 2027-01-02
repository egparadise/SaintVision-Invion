( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
PROJECT='<새로 정한 Compose 프로젝트 이름. 앞의 것과 다름>'
OUT='<새로 정한 자료 폴더의 절대 경로. 앞의 것과 다름>'
VOLUMES='<새로 정한 볼륨 이름 넷. DB, 저장소, API 설정, worker 설정. 한 칸 띄움>'
[[ $PROJECT =~ ^[a-z0-9][a-z0-9_-]{2,60}$ && $OUT = /* && $VOLUMES =~ ^[a-z][a-z0-9_-]{2,90}(\ [a-z][a-z0-9_-]{2,90}){3}$ ]] || { echo '중단: 값의 형식을 고치세요' >&2; exit 2; }
read -ra V <<<"$VOLUMES"; V+=("${V[3]}-observer"); BAD=0
[ "$(printf '%s\n' "${V[@]}" | sort -u | wc -l)" = 5 ] || { echo '중단: 볼륨 이름이 겹칩니다' >&2; exit 2; }
gone() { [ ! -e "$1" ] && [ ! -L "$1" ]; } # 끊긴 링크도 있는 것으로 봄
seen() { local l; l="$(docker "$@")" || { echo '중단: Docker를 읽지 못했습니다' >&2; exit 2; }; [ -n "$l" ]; }
no() { echo "  아직 안 됨: $1" >&2; BAD=1; }
! seen ps -aq --filter "label=com.docker.compose.project=$PROJECT" || no '이 프로젝트 이름을 쓰는 컨테이너가 있습니다. 보관한 DB를 건드리게 되므로 다른 이름을 정합니다'
! seen network ls -q --filter "label=com.docker.compose.project=$PROJECT" || no '이 프로젝트 이름의 망이 남아 있습니다. 다른 이름을 정합니다'
for v in "${V[@]}"; do ! seen volume ls -q --filter "name=^$v\$" || no "이미 있는 볼륨입니다: $v"; done
for n in postgres minio control-plane worker observer web; do ! seen ps -aq --filter "name=^/saintvision-$n\$" || no "이미 있는 컨테이너입니다: saintvision-$n. NB-353을 봅니다"; done
gone "$OUT" || no "이미 있는 폴더입니다: $OUT"
gone /root/sv-backup-db || no '앞 DB의 백업 접속 파일이 남았습니다. NB-240b로 회수합니다'
for f in /etc/saintvision/founding-server/{admin.dsn,operator.id,requester.uuid,requester.binding} /etc/saintvision/upload/{object-store,storage-account}.json; do gone "$f" || no "앞 설치의 파일이 남았습니다: $f. NB-354를 봅니다"; done
S=/etc/saintvision/founding-server
if ! gone "$S"; then [ -d "$S" ] && [ ! -L "$S" ] && L="$(find "$S" -mindepth 1 -maxdepth 1 ! -name control-key.pem ! -name signer-key.pem ! -name signer.pub ! -name public ! -name admin.dsn ! -name operator.id ! -name requester.uuid ! -name requester.binding)" || { echo '중단: 창설 상태 폴더를 읽지 못했습니다' >&2; exit 2; }
  [ -z "$L" ] || no "창설 상태 폴더에 키 말고 다른 것이 있습니다. 지우지 말고 알립니다: $L"; fi
[ "$BAD" = 0 ] || { echo '중단: 위의 것을 정리한 뒤 다시 붙입니다. 아무것도 바꾸지 않았습니다' >&2; exit 3; }
echo RESTART_NAMES_OK
)
