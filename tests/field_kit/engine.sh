#!/bin/bash
# The product's own Docker check on a named engine version with its default store, and the sudo rules of the blocks on this system's sudo.
set -euo pipefail; test "$TRIAL" = disposable; W="$PWD"; WANT="$1"
. /etc/os-release; echo "SYSTEM $ID $VERSION_ID"; for p in docker-ce docker-ce-cli containerd.io docker.io; do dpkg-query -W -f '${Package} ${Version} ${db:Status-Abbrev}\n' $p 2>/dev/null || true; done
echo "ENGINE $(docker version -f '{{.Server.Version}} api={{.Server.APIVersion}} min={{.Server.MinAPIVersion}}') $(docker info -f '{{.Driver}} {{.CgroupDriver}}/{{.CgroupVersion}} {{json .SecurityOptions}} {{json .DriverStatus}}')"
[ "$(docker version -f '{{.Server.Version}}')" = "$WANT" ] || { echo "FAIL other version"; exit 1; }
docker info -f '{{json .DriverStatus}}' | grep -q io.containerd.snapshotter.v1 || { echo "FAIL not the containerd store"; exit 1; }
cd "$W/product/services/node-agent"; I="$W/node-image"; mkdir -p "$I"; export CGO_ENABLED=0
go build -trimpath -o "$I/probe" ./tests/probe; go build -trimpath -o "$I/inv-supervisor" ./cmd/inv-supervisor; cp tests/probe/Dockerfile "$I/"; python3 "$W/product/tools/prepare_git_probe.py" "$I"
docker build -q --network=none --pull=false -t probe:one "$I"; ID="$(docker image inspect -f '{{.Id}}' probe:one)"; echo "PROBE $ID"
RC=0; INV_RUN_DOCKER_COMPAT=1 INV_NODE_IMAGE="$ID" go test -v -count=1 -run '^TestDockerLiveCompatibility$' ./runtime >"$W/compat.log" 2>&1 || RC=$?; cat "$W/compat.log"
if [ $RC = 0 ] && [ "$(grep -c -- '--- PASS: TestDockerLiveCompatibility/' "$W/compat.log")" = 4 ] && ! grep -q -- '--- SKIP' "$W/compat.log"; then echo "OK node runtime executes on $WANT"; else echo "FAIL node runtime on $WANT"; BAD=1; fi
# sudo: the two rule forms the blocks write (one command with no argument at all, one command with any arguments)
echo "SUDO $(sudo --version 2>&1 | head -1) | $(readlink -f "$(command -v sudo)") | $(readlink -f "$(command -v visudo)")"; echo "CORE $(mv --version | head -1) | $(stat --version | head -1) | $(date --version | head -1)"
sudo useradd -m -s /bin/bash trial1; printf '#!/bin/sh\necho RAN "$#" "$(id -u)"\n' >e; for n in none any; do sudo install -m 0755 e /usr/local/sbin/t-$n; done
printf 'trial1 ALL=(root) NOPASSWD: /usr/local/sbin/t-none ""\n' >r1; printf 'trial1 ALL=(root) NOPASSWD: /usr/local/sbin/t-any\n' >r2; printf 'trial1 ALL=(root NOPASSWD /x\n' >r3
t() { local want="$1" name="$2" rc=0 out; shift 2; out="$("$@" 2>&1)" || rc=$?; if { [ "$want" = yes ] && [ $rc = 0 ]; } || { [ "$want" = no ] && [ $rc != 0 ]; }; then echo "OK $name rc=$rc"; else echo "FAIL $name rc=$rc $(head -c 400 <<<"$out")"; BAD=1; fi; }
t yes 'visudo takes the no-argument rule' sudo visudo -cqf r1; t yes 'visudo takes the plain rule' sudo visudo -cqf r2; t no 'visudo refuses a broken rule' sudo visudo -cqf r3
for i in 1 2; do sudo install -m 0440 r$i /etc/sudoers.d/t-$i; done; echo "WHOLE visudo -c: $(sudo visudo -c 2>&1 | tr '\n' ';' | head -c 600) rc=$(sudo visudo -c >/dev/null 2>&1; echo $?)"
as() { sudo -u trial1 env -i PATH=/usr/bin:/bin LC_ALL=C sudo -n "$@"; }
t yes 'no-argument rule runs' as /usr/local/sbin/t-none; t no 'no-argument rule refuses an argument' as /usr/local/sbin/t-none x; t yes 'plain rule runs with arguments' as /usr/local/sbin/t-any a b; t no 'another command is refused' as /usr/bin/id
# file moves the blocks rely on: -n keeps the target, and the source then still exists
mkdir m; echo a >m/a; echo b >m/b; RC=0; mv -T -n -- m/a m/b 2>/dev/null || RC=$?; echo "MV_KEPT rc=$RC source=$([ -e m/a ] && echo stays || echo gone) target=$(cat m/b)"; [ -e m/a ] && [ "$(cat m/b)" = b ] && echo 'OK mv -n keeps both' || { echo 'FAIL mv -n'; BAD=1; }
RC=0; mv -T -n -- m/a m/c || RC=$?; [ $RC = 0 ] && [ -f m/c ] && [ ! -e m/a ] && echo 'OK mv -T -n moves to a new name' || { echo "FAIL mv new $RC"; BAD=1; }
E="$(date -u -d '2027-01-31T18:00:00+09:00' +%s)"; [ "$E" = 1801386000 ] && echo "OK date reads +09:00" || { echo "FAIL date $E"; BAD=1; }
[ "$(date -u -d '2027-01-03T00:00:00Z' +%s)" = 1798934400 ] && [ "$(date -u -d @1798934400 +%Y%m%d%H%M%S)" = 20270103000000 ] && echo 'OK date reads Z and @' || { echo FAIL date Z; BAD=1; }
[ "$(stat -c '%u:%a:%h' m/b)" = "$(id -u):$(stat -c %a m/b):1" ] && sync -f -- m && sync -- m/b && [ "$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n' | wc -c)" = 32 ] && echo 'OK stat, sync, od' || { echo FAIL stat; BAD=1; }
[ -z "${BAD:-}" ] || exit 1; echo "ENGINE_PASSED $WANT"
