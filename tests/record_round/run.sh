set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
umask 077
export HOME=/root
d=/root/interrupt
mkdir "$d"
install -d -m755 /run/sshd
for u in roundsender roundreceiver; do
    useradd -m -d "/var/lib/$u" -s /bin/bash "$u"
    install -d -m700 -o "$u" -g "$u" "/var/lib/$u/.ssh"
done
a=/var/lib/roundsender
b=/var/lib/roundreceiver
install -d -m700 -o roundsender -g roundsender "$a/export"
install -d -m700 -o roundreceiver -g roundreceiver "$b/share"
ssh-keygen -q -t ed25519 -N '' -f "$d/host"
runuser -u roundsender -- ssh-keygen -q -t ed25519 -N '' -f "$a/.ssh/key"
install -m600 -o roundreceiver -g roundreceiver "$a/.ssh/key.pub" "$b/.ssh/authorized_keys"
printf 'Host roundtarget\n HostName 127.0.0.1\n Port 22442\n User roundreceiver\n PasswordAuthentication no\n ForwardAgent no\n' >"$a/.ssh/config"
printf '[127.0.0.1]:22442 %s\n' "$(cat "$d/host.pub")" >"$a/.ssh/known_hosts"
chown roundsender:roundsender "$a/.ssh/"{known_hosts,config}
printf 'ListenAddress 127.0.0.1\nPort 22442\nHostKey %s/host\nPidFile %s/pid\nPermitRootLogin no\nUsePAM yes\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nAllowUsers roundreceiver sv-relay\nDisableForwarding yes\nSubsystem sftp internal-sftp\n' "$d" "$d" >"$d/sshd"
useradd -m -s /bin/bash sv-relay
home=$(getent passwd sv-relay | cut -d: -f6)
install -d -m755 -o root -g root "$home" "$home/.ssh"
printf 'restrict,from="127.0.0.1",command="/usr/local/bin/sv-relay-gate node3" %s\n' "$(cat "$a/.ssh/key.pub")" >"$home/.ssh/authorized_keys"
chmod 644 "$home/.ssh/authorized_keys"
install -m755 relay/access/sv-relay-gate /usr/local/bin/
install -m755 relay/access/sv-founding-backup /usr/local/sbin/
visudo -cqf relay/access/sudoers-sv-relay-control
install -m440 relay/access/sudoers-sv-relay-control /etc/sudoers.d/sv-relay
/usr/sbin/sshd -f "$d/sshd"
trap 'kill "$(cat "$d/pid")"' EXIT
export POSTGRES_PASSWORD=$(openssl rand -hex 32)
image="postgres@$(cat fixtures/tests/public_pg_pin)"
docker pull "$image" >/dev/null 2>&1
printf "%s\n" "$POSTGRES_PASSWORD" >"$d/db-secret"
docker run -d --name saintvision-postgres --mount "type=bind,src=$d/db-secret,dst=/run/secret,readonly" -e POSTGRES_PASSWORD_FILE=/run/secret -e POSTGRES_DB=saintvision -p 127.0.0.1:5432:5432 -v trial-db:/var/lib/postgresql/data "$image" >/dev/null
for i in {1..60}; do
    if docker exec saintvision-postgres pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
    sleep 1
done
export PYTHONPATH="$PWD/tools:$PWD/src:$PWD/deploy/lan:$PWD/services/control-plane/src"
/opt/saintvision/venv/bin/python -B tests/record_round/trial.py capture 2>"$d/diagnostic" || { grep -oE 'line [0-9]+,|^[A-Za-z]+(Exception|Error):' "$d/diagnostic" || true; exit 1; }
