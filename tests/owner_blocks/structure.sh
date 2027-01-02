#!/bin/bash
set -euo pipefail
[[ $RUNNER_ENVIRONMENT = github-hosted && $EUID = 0 ]]
umask 077
root=$(mktemp -d /root/snapshot.XXXXXXXX)
cd "$root"
unit=trial-$(basename "$root" | tr -d .)
trap 'systemctl stop "$unit" 2>/dev/null || true' EXIT
mkdir source
printf 'synthetic\n' >source/data
sha256sum source/data > check
check() {
  test "$(stat -c %u:%a check)" = 0:600 && sha256sum -c --quiet check
}
check
chmod 644 check
if check; then exit 1; fi
chmod 600 check
echo changed >>source/data
if check; then exit 1; fi
printf 'synthetic\n' >source/data
check
cat >"/run/systemd/system/$unit.service" <<EOF
[Service]
ExecStart=/usr/bin/sleep 900
Restart=no
EOF
systemctl daemon-reload
systemctl start "$unit"
systemctl is-active --quiet "$unit"
systemctl stop "$unit"
! systemctl is-active --quiet "$unit" || exit 1
tar cf snapshot.tar source
mkdir verify
tar xf snapshot.tar -C verify
cmp source/data verify/source/data
systemctl start "$unit"
systemctl is-active --quiet "$unit"
echo STRUCTURE_ONLY
