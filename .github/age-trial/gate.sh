# One command: check the plan, act, and prove that only age changed. Usage: gate.sh plan-install|install|remove
set -euo pipefail
export LC_ALL=C
act=${1:?}; stop() { echo "STOP: $*"; exit 1; }
have=$(dpkg-query -W -f='${db:Status-Status}' age 2>/dev/null || true)
case $act in
  install|plan-install) [ "$have" != installed ] || { echo "ALREADY_INSTALLED $(dpkg-query -W age)"; dpkg --verify age; exit 0; }
    v=$(apt-cache policy age | awk '/Candidate:/{print $2}'); [ -n "$v" ] && [ "$v" != "(none)" ] || stop "no candidate"
    cmd=(apt-get install --no-remove --no-upgrade "age=$v"); want="Inst age" ;;
  remove) [ "$have" = installed ] || { echo ALREADY_REMOVED; exit 0; }
    cmd=(apt-get remove --purge age); want="Purg age" ;;
  *) stop usage ;;
esac
plan=$("${cmd[@]}" -s) || stop "simulation failed"
got=$(awk '/^(Inst|Remv|Purg) /{print $1" "$2}' <<<"$plan")
[ "$got" = "$want" ] || stop "plan changes more than age: $(tr '\n' ';' <<<"$got")"
[ "$act" != plan-install ] || { echo PLAN_OK; exit 0; }
units() { systemctl show docker containerd -p Id -p MainPID -p InvocationID -p ActiveEnterTimestampMonotonic --no-pager; }
boxes() { command -v docker >/dev/null || [ "$(systemctl show docker -p LoadState --value)" != not-found ] || { echo no-docker; return; }
  ids=$(sudo docker ps -aq --no-trunc) || return 1; [ -z "$ids" ] || sudo docker inspect --format '{{.Id}} {{.State.Status}} {{.State.StartedAt}} {{.State.Pid}} {{.RestartCount}}' $ids | sort; }
packages() { dpkg-query -W -f='${binary:Package} ${Version} ${db:Status-Abbrev}\n' | grep -v '^age ' || true; }
b=$(units; boxes) || stop "cannot read Docker"; p=$(packages)
sudo env NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive "${cmd[@]}" -y >/tmp/age-$act.log 2>&1 || { tail -5 /tmp/age-$act.log; stop "apt failed"; }
a=$(units; boxes) || stop "cannot read Docker"
[ "$p" = "$(packages)" ] || stop "another package changed"
[ "$a" = "$b" ] || stop "a service or container restarted"
if [ "$act" = install ]; then dpkg --verify age; [ -x /usr/bin/age ] && [ -x /usr/bin/age-keygen ] || stop "missing program"
else if [ -e /usr/bin/age ] || [ -e /usr/bin/age-keygen ]; then stop "age is still there"; fi; fi
echo "AGE_${act^^}_OK"
