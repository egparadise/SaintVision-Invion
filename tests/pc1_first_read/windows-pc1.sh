# A disposable Ubuntu 24.04 with its own kernel and systemd. It answers as PC1; Windows is PC5.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
case "$1" in
packages)
  apt-get update -qq
  apt-get install -yqq --no-install-recommends openssh-server docker.io docker-compose-v2 chrony git jq curl openssl unattended-upgrades python3 iproute2 >/dev/null
  apt-get remove -yqq age python3.12-venv >/dev/null 2>&1 || true
  useradd -m -s /bin/bash -G docker pc1user
  systemctl mask sleep.target >/dev/null 2>&1
  chmod 755 /opt /srv /etc
  # The virtual machine host's own clock device, read by a normal time service.
  echo 'refclock PHC /dev/ptp0 poll 0 dpoll -2 offset 0' >/etc/chrony/conf.d/host-clock.conf
  mkdir -p /etc/systemd/system/chrony.service.d; printf '[Unit]\nConditionCapability=\nConditionVirtualization=\n' >/etc/systemd/system/chrony.service.d/trial.conf
  systemctl daemon-reload ;;
key) install -d -o pc1user -g pc1user -m 700 /home/pc1user/.ssh; tr -d '\r' >/home/pc1user/.ssh/authorized_keys
  chown pc1user:pc1user /home/pc1user/.ssh/authorized_keys; chmod 600 /home/pc1user/.ssh/authorized_keys ;;
ready)
  printf 'LogLevel DEBUG1\n' >/etc/ssh/sshd_config.d/00-trial.conf   # the reason for a refusal, nothing else
  systemctl restart ssh docker chrony
  for i in $(seq 40); do [ "$(timedatectl show -p NTPSynchronized --value)" = yes ] && docker info >/dev/null 2>&1 && break; sleep 1; done
  echo "PC1_STATE init=$(ps -p 1 -o comm=) ntp=$(timedatectl show -p NTPSynchronized --value) fs=$(findmnt -n -o FSTYPE -T /srv)" ;;
programs) apt-get install -yqq age python3.12-venv >/dev/null 2>&1 ;;
gone) : >/home/pc1user/.ssh/authorized_keys ;;
stopped) systemctl stop ssh.socket ssh.service ;;
address) ip -4 -o addr show eth0 | awk '{split($4,a,"/"); print a[1]}' ;;
host) cat /etc/ssh/ssh_host_ed25519_key.pub ;;
why) # The reason only. Addresses and fingerprints are hidden.
  want="$(tr -d '\r\n ' )"; f=/home/pc1user/.ssh/authorized_keys
  echo "SERVER key file $(stat -c '%a %U %s bytes' $f) lines $(wc -l <$f) same key $(ssh-keygen -lf $f 2>/dev/null | grep -cF -- "$want" || true)"
  stat -c 'SERVER folder %a %U' / /home /home/pc1user /home/pc1user/.ssh
  echo "SERVER account $(passwd -S pc1user | cut -d' ' -f2) nologin $([ -e /run/nologin ] && echo yes || echo no) pubkey $(sshd -T 2>/dev/null | grep -E '^(pubkeyauthentication|usepam|authorizedkeysfile) ' | tr '\n' ' ')"
  journalctl -u ssh --no-pager -o cat | grep -vE 'rexec|Forked' | tail -25 | sed -E 's/([0-9]{1,3}\.){3}[0-9]{1,3}|SHA256:[^ ]+/#/g; s/^/SERVER /' ;;
esac
