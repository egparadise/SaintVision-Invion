(
set -eu
umask 077
[ -z "${SSH_CONNECTION-}" ] && [ "$(id -u)" != 0 ] || exit 2
read -rp 'PUBLIC: ' k
[[ $k =~ ^[A-Za-z0-9+/]{68}$ ]] || exit 2
f=$(mktemp "$HOME/pc5.XXXXXXXX.pub")
printf 'ssh-ed25519 %s\n' "$k" >"$f"
ssh-keygen -lf "$f"
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
echo "KEY_FILE=$f"
)