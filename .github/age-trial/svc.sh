# needrestart behaviour on a machine running systemd. Arg: label. Runs as root; user "op" calls sudo.
set -uo pipefail
echo "### $1"; . /etc/os-release; echo "$PRETTY_NAME"; dpkg-query -W needrestart sudo sudo-rs age 2>/dev/null; readlink -f "$(command -v sudo)"
id op >/dev/null 2>&1 || useradd -m -G sudo op; echo 'op:op' | chpasswd
echo "-- sudo VAR=value as an ordinary password sudo user (no NOPASSWD)"
su op -c 'echo op | sudo -S -p "" NEEDRESTART_MODE=l env 2>&1 | grep -E "NEEDRESTART|rror|not allowed|sorry" || echo LOST'
su op -c 'echo op | sudo -S -p "" env NEEDRESTART_MODE=l env 2>&1 | grep -E "NEEDRESTART" || echo LOST'
fresh() { systemctl stop trialsvc 2>/dev/null; cat "$(readlink -f /bin/bash)" > /tmp/t; install -m755 /tmp/t /usr/local/bin/trialsvc
  printf '[Service]\nExecStart=/usr/local/bin/trialsvc -c "while :; do /usr/bin/sleep 2; done"\n[Install]\nWantedBy=multi-user.target\n' > /etc/systemd/system/trialsvc.service
  systemctl daemon-reload; systemctl start trialsvc; sleep 1; install -m755 /tmp/t /usr/local/bin/new; mv /usr/local/bin/new /usr/local/bin/trialsvc; }
[ -n "${ID:-}" ]
pid() { systemctl show trialsvc -p MainPID --value; }
for mode in l default; do
  apt-get remove --purge -y age >/dev/null 2>&1; fresh; b=$(pid)
  [ "$b" -gt 0 ] || { echo "TEST SERVICE DID NOT START"; exit 1; }
  if [ $mode = l ]; then su op -c 'echo op | sudo -S -p "" NEEDRESTART_MODE=l apt-get install -y age' > /tmp/o 2>&1
  else su op -c 'echo op | sudo -S -p "" apt-get install -y age' > /tmp/o 2>&1; fi
  echo "mode=$mode rc=$? service pid $b -> $(pid)"; grep -iE 'restart|Disabling|trialsvc' /tmp/o | head -8
done
echo "-- explicit restart=a in the config, MODE=l"
apt-get remove --purge -y age >/dev/null 2>&1; echo "\$nrconf{restart} = 'a';" > /etc/needrestart/conf.d/zz.conf; fresh; b=$(pid)
su op -c 'echo op | sudo -S -p "" NEEDRESTART_MODE=l apt-get install -y age' > /tmp/o 2>&1; echo "service pid $b -> $(pid)"; grep -iE 'restart|Disabling' /tmp/o | head -4
rm -f /etc/needrestart/conf.d/zz.conf; systemctl stop trialsvc
echo "-- document 6-1/6-2 commands here"
stat -c '%U:%G %a %n' /usr/bin/age /usr/bin/age-keygen; readlink -f /usr/bin/age; age-keygen --version; /usr/bin/sudo --version | head -1
t=$(mktemp -d); age-keygen -o $t/k 2>/dev/null; printf "x\n" | age -r "$(age-keygen -y $t/k)" -o $t/a; [ "$(age --decrypt --identity $t/k $t/a)" = x ] && echo ROUNDTRIP_OK
LC_ALL=C apt-get -s remove --purge age | tail -3
