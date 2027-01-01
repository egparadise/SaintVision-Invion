#!/bin/bash
# Hosted, disposable Ubuntu runner only. One real sshd and private mounts per slot.
set -Eeuo pipefail
trap 'echo FOUR_SETUP_FAILED_LINE "$LINENO" >&2' ERR
test "$GITHUB_ACTIONS" = true && test "$RUNNER_ENVIRONMENT" = github-hosted && test "$(id -u)" = 0 || exit 1
umask 077
D=/opt/saintvision
lab=/root/four
if [ "$1" = init ]; then
    mkdir -p "$D/repo" "$lab" /run/sshd /var/lib/sv-renewal-archive
    chmod 755 /run/sshd
    cp -R tools deploy services "$D/repo/"
    chmod -R go-w "$D/repo"
    python -m venv --system-site-packages "$D/venv"
    cp -r access-trial/access "$D/access"
    test "$(sha256sum "$D/access/SHA256SUMS" | cut -c1-64)" = 9a337dc6980858a0b704eaf706e322fdf3011b7c00b988c71e4bb20304405f98
    (cd "$D/access" && sha256sum -c --strict --quiet SHA256SUMS)
    install -m755 "$D/access/sv-relay-gate" /usr/local/bin/
    install -m755 "$D/access/sv-renewal-window" "$D/access/sv-renewal-approval" /usr/local/sbin/
    adduser --quiet --disabled-password --gecos '' sv-relay
    adduser --quiet --disabled-password --gecos '' trial-owner
    echo 'trial-owner ALL=(ALL) NOPASSWD: ALL' >/etc/sudoers.d/trial-owner
    chmod 440 /etc/sudoers.d/trial-owner
    if test -f /etc/sudoers.d/runner; then chmod 440 /etc/sudoers.d/runner; fi
    install -m440 "$D/access/sudoers-sv-relay-renewal" /etc/sudoers.d/sv-relay
    mkdir /home/sv-relay/.ssh
    chown -R root:root /home/sv-relay
    chmod 755 /home/sv-relay /home/sv-relay/.ssh "$D" "$D/access"
    chmod a+r "$D/access/"*
    ssh-keygen -q -t ed25519 -N '' -f "$lab/client"
    cat > "$D/renewal-endpoint" <<'END'
#!/bin/sh
exec /usr/bin/env -i PATH=/usr/bin:/bin PYTHONPATH=/opt/saintvision/repo:/opt/saintvision/repo/services/control-plane/src /opt/saintvision/venv/bin/python -B /opt/saintvision/repo/tools/renewal_endpoint.py "$@"
END
    chmod 755 "$D/renewal-endpoint"
    exit 0
fi
if [ "$1" = smoke ]; then
    mkdir -p /etc/saintvision/node-transition-approval
    openssl genpkey -algorithm ED25519 | openssl pkey -pubout > "$D/access/bootstrap.pub"
    openssl pkey -pubin -in "$D/access/bootstrap.pub" -outform DER | sha256sum | cut -c1-64 > "$D/access/bootstrap.spki-sha256"
    cp "$D/access/bootstrap.pub" "$D/access/ca.pem"
    echo '{}' > "$D/access/scope.json"
    chmod 644 "$D/access"/{bootstrap.pub,bootstrap.spki-sha256,ca.pem,scope.json}
    unshare --mount --propagation private bash "$0" node1 24000 > "$lab/smoke.log" 2>&1 &
    server=$!
    trap 'kill "$server" 2>/dev/null || true' EXIT
    for _ in {1..100}; do
        if test -s "$lab/node1/sshd.pid"; then
            echo FOUR_SETUP_SMOKE_OK
            kill "$server"
            wait "$server" || true
            mv "$lab/node1" "$lab/smoke-node1"
            rmdir /etc/saintvision/node-transition-approval
            exit 0
        fi
        kill -0 "$server" 2>/dev/null || break
        sleep .1
    done
    grep -E '^FOUR_SETUP|^중단:|^mount:|^unshare:|^sudo:|^bash:|^sshd:|^fatal:' "$lab/smoke.log" || true
    sed -E 's/[a-zA-Z0-9+\/=]{30,}/FILTERED/g' "$lab/smoke.log" | tail -8
    exit 1
fi
slot=$1
dir=$lab/$slot
mkdir -p "$dir/archive" "$dir/keys" "$dir/settings/node-transition-approval"
chmod 755 "$dir/keys"
test -f "$dir/host" || ssh-keygen -q -t ed25519 -N '' -f "$dir/host"
printf 'restrict,from="127.0.0.1",command="/usr/local/bin/sv-relay-gate %s" %s\n' "$slot" "$(cat "$lab/client.pub")" > "$dir/keys/authorized_keys"
chmod 644 "$dir/keys/authorized_keys"
mount --bind "$dir/keys" /home/sv-relay/.ssh
mount --bind "$dir/archive" /var/lib/sv-renewal-archive
mount --bind /etc/saintvision/node-transition-approval "$dir/settings/node-transition-approval"
mount --rbind "$dir/settings" /etc/saintvision
if ! test -f /etc/saintvision/sv-approval/slot; then
  cd "$D/access"
  echo SAME | sudo -u trial-owner -H bash ./sv-access.sh limit
fi
echo FOUR_SETUP_READY

exec /usr/sbin/sshd -D -e -f /dev/null -o ListenAddress=127.0.0.1 -o UsePAM=yes -o PasswordAuthentication=no -o DisableForwarding=yes -o PidFile="$dir/sshd.pid" -o AllowUsers=sv-relay -h "$dir/host" -p "$2"
