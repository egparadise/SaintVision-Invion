( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T4부터 다시 붙입니다' >&2; exit 2; }
GRANT='<PC3 화면의 BOOT_GRANT 뒤의 글자 전체. 파일로 나르면 이 PC의 자리 node1부터 node4>'
GRANT_SHA='<PC3 화면의 BOOT_GRANT_SHA 64자>'
SIGNATURE='<PC5 화면의 BOOT_SIGNATURE 뒤의 128자. 파일로 나르면 none>'
[[ $GRANT =~ ^[A-Za-z0-9+/=]+$ && $GRANT_SHA =~ ^[0-9a-f]{64}$ && ( $SIGNATURE =~ ^[0-9a-f]{128}$ || ( $SIGNATURE = none && $GRANT =~ ^node[1-4]$ ) ) ]] || { echo '중단: 붙여 넣은 글자를 확인하세요' >&2; exit 2; }
W="$(mktemp -d "${PRIVATE:?}/boot.XXXXXX")"; umask 077; F="/etc/saintvision/boot-relay/$GRANT/grant-$GRANT_SHA"
if [ "$SIGNATURE" = none ]; then files "$F.json" "$F.sig" || { echo '중단: PC3 화면의 해시로 온 확인과 서명이 없습니다. PC5 창의 BOOT FILES DONE을 먼저 봅니다' >&2; exit 2; }
  cat -- "$F.json" >"$W/grant.json"; cat -- "$F.sig" >"$W/grant.sig"
else base64 -d <<<"$GRANT" >"$W/grant.json"; "$PY" -I -c 'import pathlib,sys; pathlib.Path(sys.argv[2]).write_bytes(bytes.fromhex(sys.argv[1]))' "$SIGNATURE" "$W/grant.sig"; fi
[ "$(sha256sum <"$W/grant.json")" = "$GRANT_SHA  -" ] || { echo '중단: PC3 화면의 해시와 다릅니다' >&2; exit 2; }
run "$PY" "${LAN:?}/node_host_boot.py" enable --worker-root "${ROOT:?}" --document "$W/grant.json" --signature "$W/grant.sig"
systemctl is-enabled --quiet saintvision-node.service && systemctl is-active --quiet saintvision-node.service && echo BOOT_REGISTERED
)