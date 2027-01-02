( start || exit
IDP_ID='<로그인 서버 컨테이너 번호 64자>'
ADMIN='<관리자 로그인 이름>'
[[ $IDP_ID =~ ^[0-9a-f]{64}$ && $ADMIN =~ ^[A-Za-z0-9_.@-]+$ ]] || { echo '중단: 번호나 이름을 고치세요' >&2; exit 2; }
[ "$(docker inspect --type container --format '{{.Id}} {{.State.Running}}' "$IDP_ID")" = "$IDP_ID true" ] || { echo '중단: 로그인 서버가 돌고 있지 않습니다' >&2; exit 2; }
[[ ${#S0_LOGIN_HOST} -le 253 && ${S0_LOGIN_HOST-} =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ && ${S0_LOGIN_ID-} == "$IDP_ID" && ${S0_LOGIN_PORT-} == 8443 ]] || { echo 'STOP LOGIN HOST OR ID' >&2; exit 2; }
export S0_LOGIN_HOST S0_LOGIN_ID S0_LOGIN_PORT
FILE=/opt/keycloak/.keycloak/kcadm.config
kc() { docker exec "$IDP_ID" /opt/keycloak/bin/kcadm.sh "$@" --server "https://${S0_LOGIN_HOST}:8443" --realm master -r master; }
gone() { docker exec "$IDP_ID" sh -c '[ ! -e "$1" ] && [ ! -L "$1" ]' sh "$FILE"; }
if gone; then echo '저장된 접속 정보가 없습니다. 서버의 로그인은 끊지 못했습니다' >&2; exit 3; fi
FOUND="$(kc get users -q exact=true -q "username=$ADMIN" --fields id --format csv --noquotes 2>/dev/null)" || { echo '중단: 서버 세션 종료 미확인. 아래 독립 확인 절차를 따르세요' >&2; exit 3; }
[[ $FOUND =~ ^[0-9a-f-]{36}$ ]] || { echo '중단: 그 관리자를 찾지 못했습니다. 아무것도 지우지 않았습니다' >&2; exit 2; }
kc create "users/$FOUND/logout" >/dev/null 2>&1 || { echo '중단: 로그인을 끊지 못했습니다' >&2; exit 1; }
echo 'ADMIN_LOGOUT_ACCEPTED'
docker exec "$IDP_ID" rm -f -- "$FILE" || exit 1
gone || { echo 'STOP ADMIN FILE UNKNOWN' >&2; exit 1; }
echo 'ADMIN_FILE_ABSENT'
echo 'ADMIN_SESSION_CLEARED'
)
