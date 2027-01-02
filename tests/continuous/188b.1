( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
STEP='<ca 또는 sign>'
HOME_CA='/etc/saintvision/storage-ca'
# 아래는 sign에서만 쓴다
REQUEST='<PC3에서 가져온 request.csr의 절대 경로>'
REQUEST_SHA256='<PC3 화면에서 읽은 요청서의 SHA-256>'
NAME=storage.sv.internal; umask 077; ulimit -c 0
set +x +a; unset WORD two
[[ $STEP =~ ^(ca|sign)$ ]] || { echo '중단: STEP을 고치세요' >&2; exit 2; }
[[ "$(openssl version)" = 'OpenSSL 3.'* ]] || { echo '중단: OpenSSL 3이 필요합니다' >&2; exit 2; }
BASE="$(dirname -- "$HOME_CA")"; [ -d "$BASE" ] && [ ! -L "$BASE" ] && [[ "$(stat -c '%u:%a' -- "$BASE")" =~ ^0:7[05][05]$ ]] || { echo '중단: 상위 폴더가 root 소유이고 다른 계정이 쓸 수 없어야 합니다' >&2; exit 2; }
ask() { local +x two=; read -r -s -p "$1" WORD </dev/tty; echo; [ "$(printf %s "$WORD" | wc -c)" -ge 16 ] || { echo '중단: 암호는 16바이트 이상이어야 합니다' >&2; return 2; }
  [ "$2" = once ] || { read -r -s -p '같은 암호를 한 번 더: ' two </dev/tty; echo; [ "$WORD" = "$two" ] || { echo '중단: 두 암호가 다릅니다' >&2; return 2; }; }; }
pass() { printf '%s\n' "$WORD"; }
make_ca() { local +x WORD=; ask '저장소 CA 키의 새 암호(다른 키와 다르게): ' twice
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -aes-256-cbc -pass fd:3 -out "$T/ca-key.pem" 3< <(pass)
  openssl req -x509 -new -sha256 -days 365 -config "$T/ca.cnf" -key "$T/ca-key.pem" -passin fd:3 -out "$T/ca.pem" 3< <(pass); }
sign_leaf() { local +x WORD=; ask '저장소 CA 키의 암호: ' once
  openssl x509 -req -sha256 -days 90 -in "$T/request.csr" -CA "$HOME_CA/ca.pem" -CAkey "$HOME_CA/ca-key.pem" -passin fd:3 -set_serial "0x$(openssl rand -hex 16 | sed 's/^./4/')" -extfile "$T/leaf.cnf" -out "$T/out/fullchain.pem" 3< <(pass) 2>/dev/null || { echo '중단: 서명하지 못했습니다. 암호를 확인하세요' >&2; exit 1; }; }
sum() { local s; s="$(sha256sum <"$1")"; printf '%s' "${s%% *}"; }
if [ "$STEP" = ca ]; then
  [ ! -e "$HOME_CA" ] && [ ! -L "$HOME_CA" ] || { echo '중단: 저장소 CA가 이미 있습니다. 덮어쓰지 않습니다' >&2; openssl x509 -in "$HOME_CA/ca.pem" -noout -enddate >&2 || true; exit 3; }
  T="$(mktemp -d "$HOME_CA.new.XXXXXX")"; trap 'rc=$?; rm -rf -- "$T"; echo "종료 코드 $rc"' EXIT
  printf '%s\n' '[req]' 'distinguished_name=dn' 'prompt=no' 'x509_extensions=ca' '[dn]' 'CN=SaintVision Storage Gateway CA' '[ca]' 'basicConstraints=critical,CA:TRUE,pathlen:0' 'keyUsage=critical,keyCertSign' 'extendedKeyUsage=serverAuth' 'subjectKeyIdentifier=hash' "nameConstraints=critical,permitted;DNS:$NAME,excluded;DNS:.$NAME,excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:::/::" >"$T/ca.cnf"
  make_ca
  grep -q 'ENCRYPTED PRIVATE KEY' "$T/ca-key.pem" || { echo '중단: 키가 암호로 잠기지 않았습니다' >&2; exit 1; }
  rm -- "$T/ca.cnf"; mkdir "$T/issued"; sync -f "$T"; mv -nT -- "$T" "$HOME_CA"; [ ! -e "$T" ] || { echo '중단: 폴더를 놓지 못했습니다' >&2; exit 1; }
  openssl x509 -in "$HOME_CA/ca.pem" -noout -enddate; echo "STORAGE_CA_READY CA_SHA256=$(sum "$HOME_CA/ca.pem")"; exit 0
fi
files "$REQUEST" "$HOME_CA/ca.pem" "$HOME_CA/ca-key.pem"; [[ $REQUEST_SHA256 =~ ^[0-9a-f]{64}$ ]] || { echo '중단: REQUEST_SHA256을 고치세요' >&2; exit 2; }
[ "$(stat -c '%u:%a' -- "$HOME_CA")" = 0:700 ] && [ "$(stat -c '%u:%a' -- "$HOME_CA/ca-key.pem")" = 0:600 ] || { echo '중단: 저장소 CA 폴더나 키의 권한이 다릅니다' >&2; exit 2; }
OUT="$HOME_CA/issued/${REQUEST_SHA256:0:16}"; [ ! -e "$OUT" ] || { echo "중단: 이미 서명한 요청입니다. 결과는 $OUT에 있습니다" >&2; exit 3; }
T="$(mktemp -d "$HOME_CA/work.XXXXXX")"; trap 'rc=$?; rm -rf -- "$T"; echo "종료 코드 $rc"' EXIT
head -c 65536 -- "$REQUEST" >"$T/request.csr"; [ "$(sum "$T/request.csr")" = "$REQUEST_SHA256" ] || { echo '중단: 요청서가 PC3 화면의 해시와 다릅니다' >&2; exit 2; }
openssl req -in "$T/request.csr" -noout -verify 2>/dev/null || { echo '중단: 요청서의 서명이 맞지 않습니다' >&2; exit 2; }
TEXT="$(openssl req -in "$T/request.csr" -noout -text -nameopt RFC2253)"
[ "$(openssl req -in "$T/request.csr" -noout -subject -nameopt RFC2253)" = "subject=CN=$NAME" ] && grep -q 'ASN1 OID: prime256v1' <<<"$TEXT" && [ "$(grep -c '^ *X509v3 ' <<<"$TEXT")" = 1 ] && [ "$(grep -A1 'X509v3 Subject Alternative Name' <<<"$TEXT" | tail -n 1 | tr -d '[:space:]')" = "DNS:$NAME" ] ||
  { echo "중단: 요청서가 $NAME 하나만 적은 P-256 요청이 아닙니다. 서명하지 않았습니다" >&2; exit 2; }
openssl x509 -in "$HOME_CA/ca.pem" -noout -checkend 7776000 >/dev/null || { echo '중단: 저장소 CA가 90일 안에 끝납니다. 새 저장소 CA로 바꿉니다' >&2; exit 3; }
printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' 'extendedKeyUsage=serverAuth' "subjectAltName=DNS:$NAME" 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid:always' >"$T/leaf.cnf"
echo "서명할 이름: $NAME, 90일, 요청서 $REQUEST_SHA256"
mkdir "$T/out"; sign_leaf
install -m 0600 -- "$HOME_CA/ca.pem" "$T/out/ca.pem"
openssl verify -x509_strict -purpose sslserver -verify_hostname "$NAME" -CAfile "$T/out/ca.pem" "$T/out/fullchain.pem" >/dev/null || { echo '중단: 만든 인증서가 확인을 통과하지 못했습니다' >&2; exit 1; }
sync -f "$T"; mv -nT -- "$T/out" "$OUT"; [ ! -e "$T/out" ] || { echo '중단: 결과를 놓지 못했습니다' >&2; exit 1; }
openssl x509 -in "$OUT/fullchain.pem" -noout -enddate
echo "STORAGE_CERT_READY $OUT CERT_SHA256=$(sum "$OUT/fullchain.pem") CA_SHA256=$(sum "$OUT/ca.pem")"
)
