( start || exit
umask 077
P4='<같은 PC4 별칭>' WORK='<같은 WORK>' STAGE='<S1 또는 S3 또는 S8>'
filled "$P4" "$WORK" "$STAGE"; [[ $P4 =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ && $WORK =~ ^/[A-Za-z0-9._/-]+/pc4-check\.[a-zA-Z0-9]{8}$ && $WORK != */../* ]]
case "$STAGE" in S1|S8) a=(pc4-restore.json);; S3) a=(verified/result.json verified/witness.json);; *) exit 2;; esac
cd "$(mktemp -d "$HOME/pc4-return.XXXXXXXX")"; pwd
for f in "${a[@]}"; do scp -B -o StrictHostKeyChecking=yes -o UpdateHostKeys=no "$P4:$WORK/$f" .; test -s "${f##*/}"; chmod 600 "${f##*/}"; sha256sum "${f##*/}"; done
)
