#!/usr/bin/env bash
# Install or check the Ubuntu "age" package without touching anything else.
# Usage: bash age_install.sh install | verify      (an account with sudo)
# Exit 0: done. Exit 1: stopped. Nothing is retried, upgraded, restarted or removed.
set -uo pipefail
export LC_ALL=C
RECORD=/var/lib/age-install-unfinished
# apt checks the signatures. These override any looser setting on this machine.
APT=(sudo env LC_ALL=C DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get
  -o APT::Get::AllowUnauthenticated=false -o APT::Get::Force-Yes=false
  -o Acquire::AllowInsecureRepositories=false -o Acquire::AllowWeakRepositories=false
  -o Acquire::AllowDowngradeToInsecureRepositories=false -o DPkg::Lock::Timeout=120)

stop() { echo "STOP: $*" >&2; exit 1; }
halt() { stop "$*. DO NOT RE-RUN. Report it. The state before the installation is kept in $RECORD"; }

# One line for every package dpkg knows. A failed query is never read as "not installed".
packages() { dpkg-query -W -f='${binary:Package} ${Version} ${db:Status-Abbrev} ${db:Status-Status}\n'; }
age_line() { grep '^age ' <<<"$1" || [[ $? = 1 ]]; }

# Start times of Docker, containerd and every container, all other packages, and age in the last line.
state() {
  local units ids boxes=none all others age
  units=$(systemctl show docker containerd --no-pager \
    -p Id -p LoadState -p ActiveState -p MainPID -p InvocationID -p ActiveEnterTimestamp) || return 1
  [[ $(grep -c '^Id=' <<<"$units") = 2 ]] || return 1
  if [[ $(systemctl show docker -p LoadState --value) != not-found ]] || command -v docker >/dev/null; then
    # Asking a stopped Docker for its containers could start it through its socket.
    systemctl is-active -q docker || return 1
    ids=$(sudo docker ps -aq --no-trunc) || return 1
    if [[ -n $ids ]]; then
      # shellcheck disable=SC2086
      boxes=$(sudo docker inspect -f '{{.Id}} {{.State.Status}} {{.State.StartedAt}}' $ids | sort) || return 1
    fi
  fi
  all=$(packages) && age=$(age_line "$all") && others=$(grep -v '^age ' <<<"$all") || return 1
  printf '%s\n' "$units" "$boxes" "$others" "age: ${age:-absent}"
}

# Prints the version, or the problem. dpkg --verify reports a changed file only in its output.
check() {
  local all age changed
  all=$(packages) && age=$(age_line "$all") || { echo "the package list cannot be read"; return 1; }
  [[ ${age##* } = installed ]] || { echo "age is not installed"; return 1; }
  changed=$(dpkg --verify age 2>&1) && [[ -z $changed ]] || { echo "age files differ from the package: $changed"; return 1; }
  /usr/bin/age --version >/dev/null && /usr/bin/age-keygen --version >/dev/null || { echo "age does not run"; return 1; }
  cut -d' ' -f2 <<<"$age"
}

[[ $# = 1 && ( $1 = install || $1 = verify ) ]] || stop "usage: bash age_install.sh install | verify"
[[ ! -e $RECORD && ! -L $RECORD ]] || halt "an earlier installation did not finish"

if [[ $1 = verify ]]; then
  result=$(check) || stop "$result"
  echo "AGE_VERIFY_OK version=$result"; exit 0
fi

all=$(packages) && age=$(age_line "$all") || stop "the package list cannot be read. Nothing was installed"
case ${age##* } in
  installed) result=$(check) || stop "$result"
    echo "ALREADY_INSTALLED version=$result"; exit 0 ;;
  ''|config-files) ;;
  *) stop "age is in an incomplete dpkg state" ;;
esac
. /etc/os-release
[[ $ID = ubuntu && $VERSION_CODENAME =~ ^(noble|resolute)$ ]] || stop "only Ubuntu 24.04 and 26.04 were tested"

# A failure here may come from an unrelated repository, so the plan below decides.
"${APT[@]}" update >/dev/null 2>&1 || echo "note: apt-get update reported an error" >&2
plan=$("${APT[@]}" -s install --no-remove age 2>&1) || stop "apt cannot plan age: $(tail -n 2 <<<"$plan")"
changes=$(grep -E '^(Inst|Remv|Purg) ' <<<"$plan")
from="Ubuntu:[0-9.]+/$VERSION_CODENAME(-updates|-security)?"
[[ $changes =~ ^Inst\ age\ \(([^ ]+)\ $from(,\ $from)*\ \[[a-z0-9]+\]\)$ ]] \
  || stop "the plan is not one new age package from Ubuntu: $changes"
target=${BASH_REMATCH[1]}
"${APT[@]}" -y --download-only install --no-remove "age=$target" >/dev/null 2>&1 \
  || stop "age could not be downloaded. Check the internet connection. Nothing was installed"

before=$(state) || stop "Docker, containerd, containers or packages cannot be read. Nothing was installed"
sudo mkdir -m 700 "$RECORD" || stop "cannot create $RECORD. Nothing was installed"
sudo tee "$RECORD/before" <<<"$before" >/dev/null && sudo sync || halt "the state could not be saved"

log=$("${APT[@]}" -y --no-download install --no-remove "age=$target" 2>&1 </dev/null); code=$?
after=$(state) || halt "the state after the installation cannot be read"
[[ ${before%$'\n'*} = "${after%$'\n'*}" ]] || { diff <(echo "$before") <(echo "$after") >&2; halt "something other than age changed"; }
if [[ $code != 0 ]]; then
  tail -n 5 <<<"$log" >&2
  [[ $before = "$after" ]] || halt "apt-get failed with $code and age changed"
  sudo rm -r "$RECORD" || halt "apt-get failed with $code and the record could not be removed"
  stop "apt-get failed with $code. Nothing was installed or changed"
fi
result=$(check) || halt "$result"
[[ $result = "$target" ]] || halt "a different age version was installed"
sudo rm -r "$RECORD" || halt "age is installed but the record could not be removed"
echo "AGE_INSTALL_OK version=$target"
