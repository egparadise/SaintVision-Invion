( start || exit
P4='<승인된 PC4 SSH 별칭>'
OUT='<PC3 반출 계정의 기존 0700 폴더>'
DEST='<PC4 복원 계정의 기존 0700 공유 폴더>'
KNOWN='<기존 고정 호스트 키 파일 절대 경로>'
KEY='<승인된 전용 SSH 키 절대 경로>'
filled "$P4" "$OUT" "$DEST"; files "$KNOWN" "$KEY"
[[ $EUID != 0 && $P4 =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ && $DEST =~ ^/[a-zA-Z0-9._/-]+$ ]]
[[ $OUT = /* && $(realpath -e "$OUT") = "$OUT" && $(stat -c %u:%a "$OUT") = "$EUID:700" ]]
[[ $(stat -c %u:%a "$KEY") = "$EUID:600" && $KNOWN != *[[:space:]]* ]]
opts=(-o BatchMode=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o IdentitiesOnly=yes -i "$KEY" -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile="$KNOWN" -o ControlPath=none -o ClearAllForwardings=yes -o ForwardAgent=no)
remote() { ssh -n -T "${opts[@]}" "$P4" "$1"; }
umask 077
cd -P "$OUT"
d=$(mktemp -d round.XXXXXXXX)
echo "시험 폴더 $OUT/$d $DEST/$d"
r="$DEST/$d"
remote "set -eu; test \$(id -u) != 0; test \"\$(realpath -e '$DEST')\" = '$DEST'; test \"\$(stat -c %u:%a '$DEST')\" = \"\$(id -u):700\"; mkdir -m 700 '$r'"
: >"$d/empty"
scp -B -p "${opts[@]}" "$d/empty" "$P4:$r/empty"
remote "test -f '$r/empty' && test ! -L '$r/empty' && test \"\$(stat -c %u:%a:%s:%h '$r/empty')\" = \"\$(id -u):600:0:1\""
scp -B -p "${opts[@]}" "$P4:$r/empty" "$d/back"
[[ -f $d/back && ! -L $d/back && $(stat -c %u:%a:%s:%h "$d/back") = "$EUID:600:0:1" ]]
cmp "$d/empty" "$d/back"
remote "rm -- '$r/empty' && rmdir -- '$r'"
rm -- "$d/empty" "$d/back"; rmdir -- "$d"
echo BACKUP_ROUNDTRIP_OK
)
