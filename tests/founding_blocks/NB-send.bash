( start || exit
OUT='<이번 반출 폴더>' P4='<승인된 PC4 별칭>' WORK='<이번 WORK>'
filled "$OUT" "$P4" "$WORK"
[[ $P4 =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ && $WORK =~ ^/[A-Za-z0-9._/-]+/pc4-check\.[a-zA-Z0-9]{8}$ && $WORK != */../* ]]
cd -P "$OUT"; test "$PWD" = "$OUT"; test "$(stat -c %u:%a .)" = "$(id -u):700"
for f in manifest.json snapshot.dump; do test -f "$f"; test ! -L "$f"; test "$(stat -c %u:%a "$f")" = "$(id -u):600"; sha256sum "$f"; done
scp -B -o StrictHostKeyChecking=yes -o UpdateHostKeys=no manifest.json snapshot.dump "$P4:$WORK/copy/"
)
