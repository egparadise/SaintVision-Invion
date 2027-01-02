set -euo pipefail
check() {
  local role=$1
  local tool=/src/tests/check_field_additions.py
  local out pin
  out=$(python3 -IB "$tool" "$role" preview) || { echo "$out"; return 1; }
  echo "$out"
  pin=$(awk '/^CHECK_ADDITIONS /{print $3}' <<<"$out")
  [[ $pin =~ ^[a-f0-9]{64}$ ]]
  if python3 -IB "$tool" "$role" bad > /tmp/rejected 2>&1; then exit 3; fi
  grep -q 'STOP: approval mismatch' /tmp/rejected
  python3 -IB "$tool" "$role" "$pin"
  python3 -IB "$tool" "$role" preview | grep NO_ADDITIONS
  if test "$role" = pc4; then
    set -- /usr/share/python-wheels/pip-*.whl
    chmod g+w "$1"
    if python3 -IB "$tool" "$role" preview > /tmp/wrong 2>&1; then exit 9; fi
    grep 'STOP: pip wheel ownership' /tmp/wrong
    chmod g-w "$1"
  fi
  mv /usr/bin/age /usr/bin/age.original
  ln -s /usr/bin/true /usr/bin/age
  if python3 -IB "$tool" "$role" preview >/tmp/wrong 2>&1; then exit 7; fi
  grep 'STOP: executable version' /tmp/wrong
  mv -f /usr/bin/age.original /usr/bin/age
  if test "$role" != pc4; then python3 -I -m venv /tmp/"$role"; fi
  /usr/bin/age --version
  case "$role" in
    pc3) command -v sshfs tmux fusermount3 ;;
    pc4) /usr/bin/pg_restore --version | grep ' 16\.' ;;
  esac
}
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get -y -qq install --no-install-recommends python3 ca-certificates > /dev/null
case "$1" in
  pc3) apt-get install -y -qq --no-install-recommends openssh-client fuse3 libstdc++6 age >/dev/null ;;
  pc4) apt-get install -y -qq --no-install-recommends perl >/dev/null ;;
esac
python3 -V
check "$1"
