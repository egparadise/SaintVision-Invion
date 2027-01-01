#!/bin/bash
# Loopback-only hosted lab. Each SSH daemon sees a separate local approval window.
set -euo pipefail
test "$GITHUB_ACTIONS" = true && test "$RUNNER_ENVIRONMENT" = github-hosted && test "$(id -u)" = 0 || exit 1
umask 077
base=/opt/saintvision
if [ "$1" = init ]; then
    bash tests/four_live_setup.sh init
    install -Dm440 "$base/access/sudoers-sv-relay-renewal" /usr/local/share/sv-access/sudoers-sv-relay-renewal
    install -m755 "$base/access/sv-round" /usr/local/sbin/
    install -Dm600 access-trial/pc5/sv_round.py "$base/repo/fieldtrial/sv_round.py"
    install -m600 tests/site_renewal_step.py "$base/repo/fieldtrial/renewal_step.py"
    cat > "$base/renewal-step" <<'END'
#!/bin/sh
exec /usr/bin/env -i PATH=/usr/bin:/bin PYTHONPATH=/opt/saintvision/repo/tools:/opt/saintvision/repo/deploy/lan:/opt/saintvision/repo/services/control-plane/src:/opt/saintvision/repo /opt/saintvision/venv/bin/python -B /opt/saintvision/repo/fieldtrial/renewal_step.py "$@"
END
    chmod 755 "$base/renewal-step"
    touch /run/sv-round.lock
    exit 0
fi
slot=$1
[[ "$slot" =~ ^node[1-4]$ ]]
dir=/root/four/$slot
mkdir -p "$dir/archive" "$dir/keys"
chmod 755 "$dir/keys"
ssh-keygen -q -t ed25519 -N '' -f "$dir/host"
printf 'restrict,from="127.0.0.1",command="/usr/local/bin/sv-relay-gate %s" %s\n' "$slot" "$(cat /root/four/client.pub)" > "$dir/keys/authorized_keys"
chmod 644 "$dir/keys/authorized_keys"
mount --bind "$dir/keys" /home/sv-relay/.ssh
mount --bind "$dir/archive" /var/lib/sv-renewal-archive
touch "$dir/round.lock"
mount --bind "$dir/round.lock" /run/sv-round.lock
for name in node-transition-approval stop-permit renewal-relay; do
    mkdir -p "$dir/settings/$name"
    if [ "$slot" = node3 ]; then
        mount --bind "/etc/saintvision/$name" "$dir/settings/$name"
    elif [ "$name" = node-transition-approval ]; then
        cp /etc/saintvision/node-transition-approval/operator.{pub,spki-sha256} "$dir/settings/$name/"
    fi
done
mount --rbind "$dir/settings" /etc/saintvision
exec /usr/sbin/sshd -D -e -f /dev/null -o ListenAddress=127.0.0.1 -o UsePAM=yes -o PasswordAuthentication=no -o DisableForwarding=yes -o PidFile="$dir/sshd.pid" -o AllowUsers=sv-relay -h "$dir/host" -p "$2"
