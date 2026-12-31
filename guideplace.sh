bash -s <<'EOF'
set -euo pipefail
umask 077
S=$LAB/incoming
P=$LAB/program/bundle
M=$LAB/program/manifest
ls -ld $LAB/program 2>/dev/null || install -d -m 0755 $LAB/program
test -d $LAB/program && test ! -L $LAB/program || exit 1
mkdir -m 0700 "$P"
test ! -e "$M"
install -m 0600 "$S/manifest" "$M"
echo "SYNTHETIC_PIN  $M" | sha256sum -c -
while read -r hash name; do install -m 0600 "$S/bundle/$name" "$P/$name"; done < <(tr -d '\r' < "$M")
(cd "$P" && tr -d '\r' < "$M" | sha256sum -c -)
findmnt -T "$P/watch.py" -o SOURCE,FSTYPE,MAJ:MIN
findmnt -T / -o SOURCE,FSTYPE,MAJ:MIN
lsblk -o MAJ:MIN,PKNAME,TYPE,TRAN,RM,MOUNTPOINTS
echo 배치_OK
EOF
