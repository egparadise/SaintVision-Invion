( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
TOOL='<승인된 login_keys.py를 옮긴 파일의 절대 경로>'
ISSUER='<서버 설정의 identity.issuer와 글자까지 같은 주소>'
CA='<로그인 서버의 TLS를 확인할 루트 공개 인증서 파일의 절대 경로>'
KEYS_SHA='<처음에는 none. 대조한 뒤에는 KEYS_SHA256 64자>'
files "$TOOL" "$CA"; filled "$ISSUER"; [[ $KEYS_SHA =~ ^(none|[0-9a-f]{64})$ ]] || { echo '중단: KEYS_SHA는 none 또는 64자입니다' >&2; exit 2; }
AT=/etc/saintvision/login-keys
[ -d "$AT" ] || install -d -o root -g root -m 0700 -- "$AT"; [ ! -L "$AT" ] && [ "$(stat -c '%u:%a' -- "$AT")" = 0:700 ] || { echo "중단: $AT는 root 소유 0700 폴더여야 합니다" >&2; exit 2; }
install -o root -g root -m 0600 -- "$TOOL" "$AT/login_keys.py.new"
printf '%s  %s\n' '14f7b602bc20c74ab819ccd55eca6650c9e98503df616f1f4fcea7dfb04724a2' "$AT/login_keys.py.new" | sha256sum -c --status || { rm -f -- "$AT/login_keys.py.new"; echo '중단: login_keys.py가 승인된 파일이 아닙니다' >&2; exit 2; }
mv -fT -- "$AT/login_keys.py.new" "$AT/login_keys.py"
"$PYTHON_BIN" -I -B "$AT/login_keys.py" "${REPO:?}" pin "$ISSUER" "$CA" "$KEYS_SHA"
)
