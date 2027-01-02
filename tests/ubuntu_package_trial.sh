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
  python3 -IB "$tool" "$role" preview | grep -q NO_ADDITIONS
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
python3 -V
check "$1"
