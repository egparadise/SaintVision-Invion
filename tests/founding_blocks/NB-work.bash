( start || exit
umask 077
WORK="$(mktemp -d "$HOME/pc4-check.XXXXXXXX")"
mkdir -m 700 "$WORK/copy"
echo "$WORK"
)
