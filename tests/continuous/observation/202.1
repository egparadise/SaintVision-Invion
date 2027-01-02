( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
KEYS=/etc/saintvision/login-keys/login_keys.py; printf '%s  %s\n' '14f7b602bc20c74ab819ccd55eca6650c9e98503df616f1f4fcea7dfb04724a2' "$KEYS" | sha256sum -c --status || { echo '중단: 로그인 공개키 도구가 없거나 승인된 파일이 아닙니다. NB-198a부터 봅니다' >&2; exit 2; }
"$PYTHON_BIN" -I -B "$KEYS" "${REPO:?}" check 48
echo "LOGIN_KEYS_CHECKED $(date -u +%Y-%m-%dT%H:%M:%SZ)"
)
