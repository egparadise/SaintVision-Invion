( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
REQUEST='<노드 화면의 BOOT_REQUEST 뒤의 글자 전체. 파일로 나르면 그 자리 node1부터 node4>'
REQUEST_SHA='<노드 화면의 BOOT_REQUEST_SHA 64자>'
NODE='<이번에 등록하는 노드 ID>'
DSN_FILE='<PC3 비공개 런타임 DSN 파일>'
TOOL='<PC3 영구 LAN 폴더>/node_host_boot.py'
files "$DSN_FILE" "$TOOL"; filled "$NODE"; [[ $REQUEST =~ ^[A-Za-z0-9+/=]+$ && $REQUEST_SHA =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 요청 글자나 해시를 고치세요' >&2; exit 2; }
W="$(mktemp -d "${PRIVATE:?}/boot.XXXXXX")"; umask 077; SLOT=''
if [[ $REQUEST =~ ^node[1-4]$ ]]; then SLOT="$REQUEST"; F="/etc/saintvision/boot-relay/$SLOT/received-$REQUEST_SHA.json"; [ "$SLOT" != node3 ] || F="${F/received-/request-}"
  files "$F" || { echo '중단: 노드 화면의 해시로 온 요청이 없습니다' >&2; exit 2; }; cat -- "$F" >"$W/request.json"; else base64 -d <<<"$REQUEST" >"$W/request.json"; fi
[ "$(sha256sum <"$W/request.json")" = "$REQUEST_SHA  -" ] || { echo '중단: 요청이 노드 화면의 해시와 다릅니다' >&2; exit 2; }
"$PYTHON_BIN" -I -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["node"] != sys.argv[2])' "$W/request.json" "$NODE" || { echo '중단: 다른 노드의 요청입니다' >&2; exit 2; }
"$PYTHON_BIN" "$TOOL" admit --document "$W/request.json" --dsn-file "$DSN_FILE" >"$W/grant.json" || { echo '중단: 노드의 최근 신호를 확인하지 못했습니다' >&2; exit 1; }
"$PYTHON_BIN" -I -c 'import json,sys; print("만료", json.load(open(sys.argv[1]))["expires"])' "$W/grant.json"
if [ -n "$SLOT" ]; then /usr/local/sbin/sv-round boot-keep grant "$SLOT" <"$W/grant.json"; else echo "BOOT_GRANT $(base64 -w0 <"$W/grant.json")"; fi; echo "BOOT_GRANT_SHA $(sha256sum <"$W/grant.json" | cut -c1-64)"
)
