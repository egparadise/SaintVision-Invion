(
set -eu
SLOT='<PC2는 node2, PC3은 node3>'
case "$SLOT" in node2|node3) ;; *) echo '중단: PC2는 node2, PC3은 node3을 적습니다' >&2; exit 2;; esac
dest=/opt/saintvision
test "$(id -u)" = 0 || { echo '중단: root 창에서 합니다' >&2; exit 2; }
test -d "$dest" && test ! -L "$dest" && test "$(stat -c %u "$dest")" = 0 && test -z "$(find "$dest" -maxdepth 0 -perm /022 -print)" || { echo '중단: root만 바꿀 수 있는 폴더가 아닙니다' >&2; exit 2; }
echo "4445e595a657633cee1e0a7589060aa3240da35164c19a1c8d3abbe0cd451455  $dest/issuance_transfer.py" | sha256sum --check --quiet -
F="$dest/issuance-transfer-$SLOT"
for f in "$dest"/issuance-transfer-node?; do
  test "$f" = "$F" || { test ! -e "$f" && test ! -L "$f"; } || { echo "중단: 다른 PC의 실행 파일이 있습니다: $f" >&2; exit 1; }
done
W="$(mktemp "$dest/.entry.XXXXXX")"; trap 'rm -f -- "$W"' EXIT
printf '#!/bin/sh\nexec /usr/bin/python3 -EsB /opt/saintvision/issuance_transfer.py %s\n' "$SLOT" >"$W"
chown root:root "$W"; chmod 0755 "$W"
if test -e "$F" || test -L "$F"; then
  test ! -L "$F" && test -f "$F" && test "$(stat -c '%u %g %a %h' "$F")" = '0 0 755 1' && cmp -s "$W" "$F" || { echo '중단: 다른 실행 파일이 이미 있습니다. 지우지 말고 알립니다' >&2; exit 1; }
else
  sync "$W"; ln -T "$W" "$F"
fi
rm -f -- "$W"; sync "$dest"
echo "TRANSFER_ENTRY_READY $SLOT"
)
