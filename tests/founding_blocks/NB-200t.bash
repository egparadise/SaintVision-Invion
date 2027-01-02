( start || exit
set +x
test "$(id -u)" = 0
read -rs -p '로그인 서버 컨테이너 번호: ' IDP_ID </dev/tty; echo
read -rs -p '영역 이름: ' REALM </dev/tty; echo
read -rs -p '영역 번호: ' REALM_ID </dev/tty; echo
read -rs -p '소유자 번호: ' OWNER_ID </dev/tty; echo
read -rs -p '관리자 로그인 이름: ' ADMIN </dev/tty; echo
[[ $IDP_ID =~ ^[0-9a-f]{64}$ && $ADMIN =~ ^[A-Za-z0-9_.@-]+$ ]]
[[ $REALM =~ ^[A-Za-z0-9_-][A-Za-z0-9_.-]*$ && -n $REALM_ID && $OWNER_ID =~ ^[0-9a-f-]{36}$ ]]
export REALM REALM_ID OWNER_ID IDP_ID
test "$(docker inspect --type container --format '{{.Id}} {{.State.Running}}' "$IDP_ID" 2>/dev/null)" = "$IDP_ID true"
docker exec "$IDP_ID" sh -c 'test ! -e "$1" && test ! -L "$1"' sh /opt/keycloak/.keycloak/kcadm.config
docker exec -it "$IDP_ID" /opt/keycloak/bin/kcadm.sh config credentials --server http://localhost:8080 --realm master --user "$ADMIN" </dev/tty >/dev/tty
s2_checked login-read
)
