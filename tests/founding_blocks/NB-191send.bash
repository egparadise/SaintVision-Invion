( start || exit
OUT='<이번 반출 폴더>' P4='<승인된 PC4 별칭>' WORK='<이번 WORK>' MODE='<163b 또는 178>'
filled "$OUT" "$P4" "$WORK" "$MODE"; [[ $P4 =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ && $WORK =~ ^/[A-Za-z0-9._/-]+/pc4-check\.[a-zA-Z0-9]{8}$ && $WORK != */../* ]]
cd -P "$OUT"; test "$PWD" = "$OUT"; test "$(stat -c %u:%a .)" = "$(id -u):700"
a=(verify.tar pc4_restore.py); case "$MODE" in 163b) a+=(pc4_founding_restore.py);; 178) :;; *) exit 2;; esac
for f in "${a[@]}" manifest.json snapshot.dump; do test -f "$f"; test ! -L "$f"; test "$(stat -c %u:%a "$f")" = "$(id -u):600"; sha256sum "$f"; done
scp -B -o StrictHostKeyChecking=yes -o UpdateHostKeys=no "${a[@]}" "$P4:$WORK/"
scp -B -o StrictHostKeyChecking=yes -o UpdateHostKeys=no manifest.json snapshot.dump "$P4:$WORK/copy/"
)
