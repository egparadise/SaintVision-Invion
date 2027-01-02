( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
ROLE='<product, owner, operator 중 하나>'
SRC='<옮겨 온 공개키 파일의 절대 경로>'
PIN='<만든 PC의 화면에서 적은 지문 64자>'
case "$ROLE" in product) DIR=issuance;; owner) DIR=approval-mode;; operator) DIR=.;; *) echo '중단: ROLE에는 product, owner, operator 중 하나만 적습니다' >&2; exit 2;; esac
files "$SRC"; [[ $PIN =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 지문은 소문자 16진수 64자입니다' >&2; exit 2; }
KEYTYPE="$(openssl pkey -pubin -in "$SRC" -noout -text | head -n 1)"; [[ $KEYTYPE = ED25519* ]] || { echo '중단: Ed25519 공개키가 아닙니다' >&2; exit 2; }
GOT="$(openssl pkey -pubin -in "$SRC" -outform DER | sha256sum)"; [ "$GOT" = "$PIN  -" ] || { echo '중단: 공개키의 지문이 적은 값과 다릅니다' >&2; exit 2; }
T=/etc/saintvision/node-transition-approval; [ "$ROLE" != operator ] || [ -e "$T" ] || [ -L "$T" ] || install -d -o root -g root -m 0700 -- "$T"
[ "$(stat -c '%u' -- "$T")" = 0 ] && [ ! -L "$T" ] || { echo '중단: 신뢰 폴더가 root 소유가 아닙니다' >&2; exit 2; }
for p in "$T"/issuance/*.spki-sha256 "$T"/approval-mode/*.spki-sha256 "$T"/operator.spki-sha256; do
  [ -e "$p" ] || continue
  [ "$(tr -d '[:space:]' <"$p")" != "$PIN" ] || { echo "중단: 같은 지문이 이미 설치돼 있습니다: $p" >&2; exit 2; }
done
[ -d "$T/$DIR" ] || install -d -o root -g root -m 0700 -- "$T/$DIR"
[ "$(stat -c '%u' -- "$T/$DIR")" = 0 ] && [ ! -L "$T/$DIR" ] || { echo '중단: 설치 폴더가 root 소유가 아닙니다' >&2; exit 2; }
PUB="$T/$DIR/$ROLE.pub"; [ ! -L "$PUB" ] && [ ! -e "$T/$DIR/$ROLE.spki-sha256" ] && [ ! -L "$T/$DIR/$ROLE.spki-sha256" ] || { echo "중단: 이미 설치된 파일이 있습니다: $ROLE" >&2; exit 2; }
place() { local s; s="$(sha256sum <"$1")" && sync -- "$1" && mv -T -n -- "$1" "$2" && [ ! -e "$1" ] && [ "$(sha256sum <"$2")" = "$s" ] && sync -- "$(dirname -- "$2")" || { echo "중단: 파일을 제자리에 놓지 못했습니다: $2" >&2; return 1; }; } # 다 쓴 파일만 한 번에 놓음
umask 077; NEW="$(mktemp -d "$T/$DIR/.new.XXXXXX")"; openssl pkey -pubin -in "$SRC" -pubout >"$NEW/pub"; printf '%s\n' "$PIN" >"$NEW/pin"
if [ ! -e "$PUB" ]; then place "$NEW/pub" "$PUB"
elif cmp -s -- "$NEW/pub" "$PUB"; then echo '앞에서 끊긴 설치를 이어 갑니다'
else rm -r -- "$NEW"; echo "중단: 이미 설치된 파일이 있습니다: $ROLE.pub" >&2; exit 2; fi
place "$NEW/pin" "$T/$DIR/$ROLE.spki-sha256"; rm -r -- "$NEW"
GOT="$(openssl pkey -pubin -in "$T/$DIR/$ROLE.pub" -outform DER | sha256sum)"; [ "$GOT" = "$PIN  -" ] || { echo '중단: 설치한 파일이 다릅니다' >&2; exit 1; }
echo "PUBLIC_KEY_INSTALLED $ROLE $PIN"
)
