( start || exit
KNOWN='<기존 고정 호스트 키 파일 절대 경로>'
KEY='<승인된 전용 SSH 키 절대 경로>'
files "$KNOWN" "$KEY"
[[ $EUID != 0 && $(stat -c %u:%a "$KEY") = "$EUID:600" && $KNOWN != *[[:space:]]* ]]
opts=(-o BatchMode=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o IdentitiesOnly=yes -i "$KEY" -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile="$KNOWN" -o ControlPath=none -o ClearAllForwardings=yes -o ForwardAgent=no)
umask 077
P4='<같은 PC4 별칭>' WORK='<같은 WORK>' STAGE='<S1 또는 S3 또는 S8>'
filled "$P4" "$WORK" "$STAGE"; [[ $P4 =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ && $WORK =~ ^/[A-Za-z0-9._/-]+/pc4-check\.[a-zA-Z0-9]{8}$ && $WORK != */../* ]]
case "$STAGE" in S1|S8) a=(pc4-restore.json);; S3) a=(verified/result.json verified/witness.json);; *) exit 2;; esac
cd "$(mktemp -d "$HOME/pc4-return.XXXXXXXX")"; pwd
for f in "${a[@]}"; do scp -B "${opts[@]}" "$P4:$WORK/$f" .; test -s "${f##*/}"; chmod 600 "${f##*/}"; sha256sum "${f##*/}"; done
)
