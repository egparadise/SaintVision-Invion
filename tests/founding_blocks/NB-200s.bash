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
3b9522aab015017a8ae0360e98c2241e8397eba2bb6f19d5e56c4e009533a648  s0_portal.py
6e9cb3c432fa56c7627a8ae19fad589dc9a20d6e4d8671d9ebf7bdaa55c58e7f  s2_loopback.py
ba5b6852cc2f06570449051ba237ed6a4036da5ba342e95197c735b99f8f81d5  s0_login.py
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
export LIVE INV_GATEWAY_MANAGER INV_GATEWAY_IPV4 REPO PYTHON_BIN
s2_checked evidence
)
