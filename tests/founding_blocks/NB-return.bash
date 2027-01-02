( start || exit
umask 077
P4='<같은 PC4 별칭>' WORK='<같은 WORK>' RESULT='<PC4 저장 줄의 절대 경로>' HASH='<PC4에서 독립 확인한 결과 SHA-256>'
filled "$P4" "$WORK" "$RESULT" "$HASH"
[[ $P4 =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ && $WORK =~ ^/[A-Za-z0-9._/-]+/pc4-check\.[a-zA-Z0-9]{8}$ && $WORK != */../* ]]
[[ $RESULT == "$WORK/"* && ${RESULT#"$WORK/"} =~ ^out\.[a-zA-Z0-9]{6}/restore-result\.json$ && $HASH =~ ^[0-9a-f]{64}$ ]]
cd "$(mktemp -d "$HOME/pc4-return.XXXXXXXX")"; pwd
scp -B -o StrictHostKeyChecking=yes -o UpdateHostKeys=no "$P4:$RESULT" .
test -s restore-result.json; test ! -L restore-result.json; chmod 600 restore-result.json
printf '%s  restore-result.json\n' "$HASH" | sha256sum -c -
)
