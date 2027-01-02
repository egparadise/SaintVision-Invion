( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
D=/etc/saintvision; F=$D/revocations.json
[ -d "$D" ] && [ ! -L "$D" ] && [ "$(stat -c %u -- "$D")" = 0 ] && [ $(( 8#$(stat -c %a -- "$D") & 8#022 )) = 0 ] || { echo "중단: $D는 root만 바꿀 수 있는 폴더여야 합니다" >&2; exit 2; }
if [ ! -e "$F" ] && [ ! -L "$F" ]; then
  TMP="$(umask 077; mktemp "$D/.revocations.XXXXXX")"; printf '[]\n' >"$TMP"; sync -- "$TMP"
  mv -T -n -- "$TMP" "$F"; [ ! -e "$TMP" ] || { rm -- "$TMP"; echo '중단: 그사이에 같은 이름이 생겼습니다. 다시 붙입니다' >&2; exit 3; }
  sync -- "$D"
fi
[ -f "$F" ] && [ ! -L "$F" ] && [ "$(stat -c %u:%a:%h -- "$F")" = 0:600:1 ] || { echo "중단: $F는 다른 이름이 없는 root 소유 0600의 보통 파일이어야 합니다" >&2; exit 2; }
[ "$(sha256sum <"$F")" = '37517e5f3dc66819f61f5a7bb8ace1921282415f10551d2defa5c3eb0985b570  -' ] || { echo '중단: 이미 다른 내용이 있습니다. 지우거나 바꾸지 말고 알립니다' >&2; exit 3; }
echo "REVOCATIONS_READY 0 $F"
)
