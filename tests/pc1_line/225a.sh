(
set -euo pipefail; umask 077; export LC_ALL=C
trap 'r=$?; echo "종료 코드 $r"' EXIT
STEP='<add 또는 remove>'
KEY_FILE='<PC5 공개키 파일의 절대 경로>'
KEY_FP='<PC5 화면에서 적어 온 공개키 지문. SHA256:으로 시작>'
HOST_FP='<보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작>'
FROM='<PC5의 내부망 IPv4 주소>'
die() { echo "중단: $*. 바꾸지 않았습니다" >&2; exit 2; }
[[ $STEP = add || $STEP = remove ]] || die 'STEP은 add 또는 remove입니다'
[[ $KEY_FP =~ ^SHA256:[A-Za-z0-9+/]{43}$ && $HOST_FP =~ ^SHA256:[A-Za-z0-9+/]{43}$ ]] || die '지문 두 개를 SHA256:부터 모두 적으세요'
[[ $FROM =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die 'FROM은 숫자 네 개의 주소입니다'
[ "$(id -u)" != 0 ] || die 'root가 아니라 평소 쓰는 계정으로 하세요'
[ -z "${SSH_CONNECTION-}" ] || die 'SSH 창입니다. PC1 앞에서 하세요'
p=$$; while [ "$p" -gt 1 ]; do case "$(ps -o comm= -p "$p")" in sshd*) die 'SSH에서 시작한 창입니다. PC1 앞에서 하세요';; esac; p="$(ps -o ppid= -p "$p" | tr -d ' ')"; done
for t in ssh-keygen ssh-keyscan stat cmp mktemp; do command -v "$t" >/dev/null || die "$t가 없습니다"; done

[ -f "$KEY_FILE" ] && [ ! -L "$KEY_FILE" ] && [ "$(grep -c . "$KEY_FILE")" = 1 ] || die '공개키 파일은 한 줄짜리 보통 파일이어야 합니다'
! grep -q 'PRIVATE KEY' "$KEY_FILE" || die '개인키입니다. 공개 쪽(.pub)만 가져오세요'
read -r type key rest <"$KEY_FILE" || true
[[ $type = ssh-ed25519 && $key =~ ^AAAA[A-Za-z0-9+/]{60,80}={0,2}$ ]] || die 'ed25519 공개키가 아닙니다'
[ "$(ssh-keygen -lf "$KEY_FILE" | cut -d' ' -f2)" = "$KEY_FP" ] || die '공개키가 적어 온 지문과 다릅니다'
[ "$(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | cut -d' ' -f2)" = "$HOST_FP" ] || die '이 PC의 호스트 키가 보관된 값과 다릅니다. PC1이 맞는지 보고 알려 주세요'
seen="$(ssh-keyscan -T 5 -t ed25519 127.0.0.1 2>/dev/null | ssh-keygen -lf - 2>/dev/null | cut -d' ' -f2)" || true
[ "$seen" = "$HOST_FP" ] || die 'SSH 서버가 꺼져 있거나 다른 호스트 키로 답합니다'

D="$HOME/.ssh"; F="$D/authorized_keys"; LINE="from=\"$FROM\",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ssh-ed25519 $key pc5-first"
own() { [ ! -L "$1" ] && [ -O "$1" ] && (( (8#$(stat -c %a "$1") & 8#022) == 0 )) || die "$1이 링크이거나, 이 계정의 것이 아니거나, 다른 사람이 쓸 수 있습니다"; }
own "$HOME"; [ ! -e "$D" ] && [ ! -L "$D" ] || own "$D"
if [ -e "$F" ] || [ -L "$F" ]; then [ -f "$F" ] || die "$F가 보통 파일이 아닙니다"; own "$F"; fi
count() { [ ! -f "$1" ] && echo 0 || grep -cF -- "$key" "$1" || true; }
[ "$(count "$F"2)" = 0 ] || die '같은 열쇠가 authorized_keys2에 있습니다'
n="$(count "$F")"; same=0; [ ! -f "$F" ] || same="$(grep -cxF -- "$LINE" "$F" || true)"
[ "$n" = "$same" ] && [ "$n" -le 1 ] || die '같은 열쇠가 다른 조건으로 있거나 두 번 이상 있습니다'
others="$([ ! -f "$F" ] && echo 0 || grep -vF -- "$key" "$F" | grep -cE '^[^#[:space:]]' || true)"
echo "계정        $(id -un)"
echo "호스트 키   보관된 값과 같음"
echo "공개키      $KEY_FP"
echo "받을 주소   $FROM"
echo "이미 있는 다른 열쇠 $others개 (건드리지 않음)"
if [ "$STEP" = add ] && [ "$n" = 1 ]; then echo '이미 등록되어 있습니다'; echo PC1_KEY_READY; exit 0; fi
if [ "$STEP" = remove ] && [ "$n" = 0 ]; then echo '등록된 열쇠가 없습니다'; echo PC1_KEY_REMOVED; exit 0; fi
[ "$STEP" = add ] && word=REGISTER || word=REMOVE
read -r -p "종이의 값과 같으면 $word 를 적으세요: " a </dev/tty; [ "$a" = "$word" ] || die '확인하지 않았습니다'

[ -d "$D" ] || mkdir -m 0700 "$D"
T="$(mktemp "$D/ak.XXXXXX")"; trap 'r=$?; rm -f -- "$T"; echo "종료 코드 $r"' EXIT
if [ "$STEP" = add ]; then
  [ ! -f "$F" ] || cat -- "$F" >"$T"
  [ ! -s "$T" ] || [ "$(tail -c1 "$T" | od -An -tx1 | tr -d ' ')" = 0a ] || echo >>"$T"
  printf '%s\n' "$LINE" >>"$T"
else
  grep -vxF -- "$LINE" "$F" >"$T" || true
fi
chmod 0600 "$T"; sync -- "$T"; mv -fT -- "$T" "$F"; sync -- "$D"
want=1; [ "$STEP" = add ] || want=0
[ "$(grep -cxF -- "$LINE" "$F" || true)" = "$want" ] || { echo '중단: 놓은 파일이 다릅니다. 그대로 두고 알려 주세요' >&2; exit 2; }
[ "$(grep -vF -- "$key" "$F" | grep -cE '^[^#[:space:]]' || true)" = "$others" ] || { echo '중단: 다른 열쇠의 수가 달라졌습니다. 그대로 두고 알려 주세요' >&2; exit 2; }
[ "$STEP" = add ] && echo PC1_KEY_READY || echo PC1_KEY_REMOVED
)
