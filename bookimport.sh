bash -s <<'EOF'
set -euo pipefail
umask 077
H=$LAB/program/public-r7
mkdir -m 0700 "$H"
gpg --homedir "$H" --import $LAB/program/public-r7.asc
gpg --homedir "$H" --with-subkey-fingerprint --list-keys
read -r -p '별도 기록과 대조한 주키 지문: ' F </dev/tty
read -r -p '대조한 암호화 서브키 지문: ' E </dev/tty
actual=$(gpg --homedir "$H" --with-colons --with-subkey-fingerprint --list-keys | awk -F: '$1=="fpr"{print $10}')
printf '%s\n' "$actual"
test "$actual" = "$(printf '%s\n%s' "$F" "$E")"
printf '%s:6:\n' "$F" | gpg --homedir "$H" --import-ownertrust
mkdir -m 0700 $LAB/program/drill-r7
cd $LAB/program/drill-r7
printf '%s\n' 'r7 synthetic round trip' > fixture.txt
sha256sum fixture.txt > fixture.sha256
gpg --homedir "$H" --batch --compress-algo none --recipient "$E!" --output fixture.gpg --encrypt fixture.txt
echo 암호화_OK
EOF
