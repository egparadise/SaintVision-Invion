bash -s <<'EOF'
set -euo pipefail
umask 077
mountpoint -q $LAB/usb
findmnt -T $LAB/usb
lsblk -o NAME,TYPE,TRAN,RM,UUID,MOUNTPOINTS
export GPG_TTY="$(tty)"
K=$LAB/usb/gpg-r7
mkdir -m 0700 "$K"
gpg --homedir "$K" --quick-generate-key 'Cold Backup R7' rsa3072 cert 2y
F=$(gpg --homedir "$K" --with-colons --list-keys | awk -F: '$1=="fpr"{print $10;exit}')
gpg --homedir "$K" --quick-add-key "$F" rsa3072 encrypt 2y
gpg --homedir "$K" --with-subkey-fingerprint --list-keys "$F"
gpg --homedir "$K" --armor --export "$F" > public-r7.asc
echo 공개키_OK
EOF
