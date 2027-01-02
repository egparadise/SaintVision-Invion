set -euo pipefail
ADDR='<PC1 주소>'
HOST_FP='<PC1 호스트 지문>'
CHECK='<first 또는 again>'
[[ $ADDR =~ ^[0-9]+[.][0-9]+[.][0-9]+[.][0-9]+$ && $CHECK =~ ^(first|again)$ ]]
ssh-keygen -l -F "$ADDR" -f /run/known | grep -F -- "$HOST_FP" >/dev/null
payload=$( { printf 'PORTS=34501,34502\nCHECK=%s\n' "$CHECK"; cat <<'READ_PC1'
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin
say() { printf 'R|%s|%s|%s\n' "$1" "$2" "$(printf '%s' "$3" | tr '\n|' '; ')"; }
py="$(/usr/bin/python3 -ISB -c 'import platform,sys; o=platform.freedesktop_os_release(); assert (o.get("ID"),o.get("VERSION_ID"),o.get("VERSION_CODENAME"),sys.version_info[:2]) in {("ubuntu","24.04","noble",(3,12)),("ubuntu","26.04","resolute",(3,14))}; print("python%d.%d"%sys.version_info[:2])' 2>/dev/null)" || py=
init="$(ps -p 1 -o comm= 2>/dev/null)"
ven=no; if [ -n "$py" ] && [ "$(readlink -f /usr/bin/python3)" = "/usr/bin/$py" ]; then "/usr/bin/$py" -IBc 'import venv, ensurepip' 2>/dev/null && ven=yes; else py=; fi
if [ -z "$init" ]; then v=UNREAD; elif [ "$(uname -m)" = x86_64 ] && [ "$init" = systemd ] && [ -n "$py" ]; then v=OK; else v=DIFF; fi
say 11 $v "$(uname -m) init=$init ubuntu=$(sed -n 's/^VERSION_ID=//p' /etc/os-release) python=${py:-unsupported}"
if ver="$(docker version -f '{{.Server.Version}} {{.Server.Os}}' 2>/dev/null)" && [ -n "$ver" ]; then
  comp="$(docker compose version --short 2>/dev/null)"; case "${comp#v}" in 2.*) v=OK;; *) v=DIFF;; esac
  drv="$(docker info -f '{{.Driver}} cgroup={{.CgroupVersion}}' 2>/dev/null)" && [ -n "$drv" ] || v=UNREAD
  say 12 $v "engine=$ver driver=$drv compose=${comp:-none}"
  cpu="$(docker info -f '{{.NCPU}} {{.MemTotal}}' 2>/dev/null)" || cpu=; own="$(nproc --all) $(( $(awk '/^MemTotal:/{print $2}' /proc/meminfo) * 1024 ))" || own=
  if [ -z "$cpu" ] || [ -z "$own" ]; then v=UNREAD; elif [ "$cpu" = "$own" ]; then v=OK; else v=DIFF; fi; say 13 $v "docker=$cpu host=$own"
  if ids="$(docker ps -aq 2>/dev/null)" && { [ -z "$ids" ] || ids="$(docker inspect -f '{{.Name}} {{.State.Status}} {{.HostConfig.RestartPolicy.Name}}' $ids 2>/dev/null)"; }; then say 18 VALUE "${ids:-no containers}"; else say 18 UNREAD 'containers: no answer'; fi
else
  for n in 12 13 18; do say $n UNREAD 'docker: no answer or no permission'; done
fi
v=OK; t=; for d in /srv /var/lib/docker /etc; do
  [ ! -L $d ] || v=DIFF; k="$(findmnt -n -o FSTYPE -T $d 2>/dev/null)"; t="$t $d=${k:-none}"
  case "$k" in ext4|xfs|btrfs) ;; '') [ $v = DIFF ] || v=UNREAD;; *) v=DIFF;; esac; done; say 14 $v "$t"
base=; for c in ssh ssh-keygen tar gzip ip find flock sha256sum docker; do command -v $c >/dev/null || base="$base $c"; done
add=; for c in git jq openssl curl age age-keygen; do command -v $c >/dev/null || add="$add $c"; done; [ $ven = yes ] || add="$add $py-venv"
opt=; for c in sshfs rsync tmux psql pg_dump pg_restore; do command -v $c >/dev/null || opt="$opt $c"; done
if [ -z "$py" ] || [ -n "$base" ]; then v=DIFF; elif [ -n "$add" ]; then v=INSTALL; else v=OK; fi; say 15 $v "missing now:$base to install:$add not needed on PC1:$opt"
busy=; seen=yes; for q in $(echo "$PORTS" | tr , ' '); do e="$(ss -Hltun "sport = :$q" 2>&1 >/dev/null)" && [ -z "$e" ] && o="$(ss -Hltun "sport = :$q" 2>/dev/null)" || { seen=no; break; }; [ -z "$o" ] || busy="$busy $q"; done
if [ $seen = no ]; then say 16 UNREAD 'ss: missing or failed'; elif [ -n "$busy" ]; then say 16 DIFF "busy:$busy"; else say 16 OK 'ports free'; fi
ntp="$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" || ntp=
case "$ntp" in yes) v=OK;; no) v=DIFF;; *) v=UNREAD;; esac; say 17 $v "epoch=$(date +%s) zone=$(timedatectl show -p Timezone --value 2>/dev/null)"
v=OK; t=; for d in /opt /srv /etc; do [ -x $d ] || { v=UNREAD; t="$t $d=cannot enter"; }; done
ours=OK; gone="/opt/saintvision /srv/saintvision-node /etc/saintvision"
if [ "$CHECK" = again ]; then ours=PLACED; gone="/srv/saintvision-node /etc/saintvision"; o=/opt/saintvision; m="$(stat -c '%U %G %a' $o 2>/dev/null)"; [ ! -L $o ] && [ -d $o ] && [ "$m" = 'root root 755' ] || { v=DIFF; t="$t $o=${m:-none}"; }; fi
for d in $gone; do if [ -e $d ] || [ -L $d ]; then v=DIFF; t="$t $(stat -c '%n %U %a %F' $d)"; fi; done
for d in /opt /srv /etc; do m="$(stat -c '%U %a' $d 2>/dev/null)"; case "$m" in 'root 755'|'root 711'|'root 750') ;; '') [ $v = DIFF ] || v=UNREAD; t="$t $d=unread";; *) v=DIFF; t="$t $d=$m";; esac; done; [ $v != OK ] || v=$ours; say 19 $v "$CHECK:${t:- nothing unexpected, parents root only}"
up="$(systemctl is-enabled unattended-upgrades 2>/dev/null)"; sl="$(systemctl is-enabled sleep.target 2>/dev/null)"
if [ -z "$sl" ] || ! rb="$(apt-config dump --format '%v%n' Unattended-Upgrade::Automatic-Reboot 2>/dev/null)"; then v=UNREAD; else
  v=OK; [ "$sl" = masked ] || v=DIFF; case "$rb" in ''|false|no|off|without|disable|0) ;; *) v=DIFF;; esac; fi
say 20 $v "sleep=$sl upgrades=${up:-none} auto reboot=${rb:-not set} up=$(cut -d. -f1 /proc/uptime)s"
v=VALUE; t=; for d in /srv /var/lib/docker /var /; do o="$(df -PB1 $d 2>/dev/null | awk 'NR==2{print $6, $4}')"; [ -n "$o" ] || v=UNREAD; t="$t $d:${o:-unread}"; done; say 21 $v "$t"
echo END
READ_PC1
} | base64 -w0 )
ssh -F none -i /run/trial-login -l trialuser -T -oBatchMode=yes -oIdentitiesOnly=yes -oStrictHostKeyChecking=yes -oHostKeyAlgorithms=ssh-ed25519 -oUserKnownHostsFile=/run/known -oGlobalKnownHostsFile=none -oConnectTimeout=10 "$ADDR" "echo $payload | base64 -d | bash"
