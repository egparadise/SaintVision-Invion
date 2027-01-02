( start || exit
umask 077; WORK="$(mktemp -d "$HOME/saintvision-share/pc4-check.XXXXXXXX")"; mkdir -m 700 "$WORK/copy"; echo "WORK $WORK"; df -PB1 "$WORK" /tmp /
)
