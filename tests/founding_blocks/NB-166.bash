( start || exit
IDP_ID='<로그인 서버 컨테이너 번호 64자>'
ADMIN='<관리자 로그인 이름>'
[[ $IDP_ID =~ ^[0-9a-f]{64}$ && $ADMIN =~ ^[A-Za-z0-9_.@-]+$ ]] || { echo '중단: 번호나 이름을 고치세요' >&2; exit 2; }
[ "$(docker inspect --format '{{.Id}} {{.State.Running}}' "$IDP_ID")" = "$IDP_ID true" ] || { echo '중단: 로그인 서버가 돌고 있지 않습니다' >&2; exit 2; }
FILE=/opt/keycloak/.keycloak/kcadm.config
kc() { docker exec "$IDP_ID" /opt/keycloak/bin/kcadm.sh "$@" --server http://localhost:8080 --realm master -r master; }
gone() { docker exec "$IDP_ID" sh -c '[ ! -e "$1" ] && [ ! -L "$1" ]' sh "$FILE"; }
if gone; then echo '저장된 접속 정보가 없습니다. 서버의 로그인은 끊지 못했습니다' >&2; exit 3; fi
FOUND="$(kc get users -q exact=true -q "username=$ADMIN" --fields id --format csv --noquotes 2>/dev/null)" || { echo '중단: 저장된 접속이 이미 끝났습니다. 다시 로그인한 뒤 이 블록을 붙입니다' >&2; exit 3; }
[[ $FOUND =~ ^[0-9a-f-]{36}$ ]] || { echo '중단: 그 관리자를 찾지 못했습니다. 아무것도 지우지 않았습니다' >&2; exit 2; }
kc create "users/$FOUND/logout" >/dev/null 2>&1 || { echo '중단: 로그인을 끊지 못했습니다' >&2; exit 1; }
if kc get serverinfo --fields systemInfo >/dev/null 2>&1; then echo '중단: 끊은 뒤에도 접속됩니다' >&2; exit 1; fi
docker exec "$IDP_ID" rm -f -- "$FILE"; gone || { echo '중단: 저장된 파일이 남아 있습니다' >&2; exit 1; }
if kc get serverinfo --fields systemInfo >/dev/null 2>&1; then echo '중단: 파일을 지운 뒤에도 접속됩니다' >&2; exit 1; fi
echo 'ADMIN_SESSION_CLEARED'
)
