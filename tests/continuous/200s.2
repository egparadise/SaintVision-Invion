export S0_LOGIN_HOST='<로그인 서버의 승인된 DNS 이름>'
export S0_LOGIN_IPV4='<승인 IPv4>'
export S0_LOGIN_ID='<승인된 로그인 컨테이너 전체 ID>'
export S0_LOGIN_PORT='<컨테이너 내부 TLS 포트>'
export S0_DNS_SHA256='<비공개 DNS 검토 기록 해시>'
export IDP_ID='<실제로 대조한 로그인 컨테이너 전체 ID>'
export S2_KIT='<세 도구가 있는 절대경로>'
export S0_CA='<승인된 단일 CA PEM 절대경로>'
export S0_CA_SHA256='<파일의 소문자 SHA-256>'
export S0_LEAF_SHA256='<리프 DER의 소문자 SHA-256>'
s2_checked() (
  set -euo pipefail
  filled "${S2_KIT:?}" "${PYTHON_BIN:?}" "${REPO:?}"
  cd -- "$S2_KIT"
  test "$PWD" = "$(pwd -P)"
  test "$(stat -c '%u:%a' .)" = 0:700
  test "$(find . -mindepth 1 -maxdepth 1 | wc -l)" -eq 3
  for f in s0_portal.py s2_loopback.py s0_login.py; do
    test -f "$f" && test ! -L "$f" || exit 1
    test "$(stat -c '%u:%a:%h' "$f")" = 0:600:1
  done
  sha256sum -c --quiet - <<'SUM'
1b1408403f4e636e2afa110692db3d9b4007c53a66b24ca5160e479b86bb4dd3  s0_portal.py
6e9cb3c432fa56c7627a8ae19fad589dc9a20d6e4d8671d9ebf7bdaa55c58e7f  s2_loopback.py
cff7d17b10e47c8df8c88efaa46c8811ec1f0229654212b56549af97ae40bb6a  s0_login.py
SUM
  if [ "$1" = evidence ]; then
    "$PYTHON_BIN" -I -B "$S2_KIT/s0_portal.py"
  elif [ "$1" = login-read ]; then
    "$PYTHON_BIN" -I -B "$S2_KIT/s0_login.py"
  else
    "$PYTHON_BIN" -I -B "$S2_KIT/s2_loopback.py" "$1"
  fi
)
( start || exit
export REPO PYTHON_BIN
s2_checked evidence
)
