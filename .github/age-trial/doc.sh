set -uo pipefail
hr() { echo; echo "=== $*"; }
hr "simulation, English and Korean"
sudo apt-get remove --purge -y age >/dev/null 2>&1
apt-cache policy age; apt-get -s install age | tail -3
sudo apt-get install -y language-pack-ko-base >/dev/null 2>&1; sudo locale-gen ko_KR.UTF-8 >/dev/null
LANG=ko_KR.UTF-8 LC_ALL=ko_KR.UTF-8 apt-get -s install age | tail -3
hr "age 4-2, 6-1, 6-2"
sudo NEEDRESTART_MODE=l apt-get install -y age | tail -3
bash -euo pipefail -c 'dpkg -s age | grep -E "^(Package|Status|Version|Depends):"; dpkg -L age | grep -E "^/usr/bin/age"; dpkg --verify age; test "$(readlink -f /usr/bin/age)" = /usr/bin/age; test "$(readlink -f /usr/bin/age-keygen)" = /usr/bin/age-keygen; stat -c "%U:%G %a %n" /usr/bin/age /usr/bin/age-keygen; age --version; age-keygen --version'; echo rc=$?
bash -euo pipefail -c '
  tmp="$(mktemp -d)"; trap "rm -rf \"$tmp\"" EXIT
  /usr/bin/age-keygen -o "$tmp/smoke.key" 2>/dev/null
  pub="$(/usr/bin/age-keygen -y "$tmp/smoke.key")"
  printf "saintvision-age-smoke\n" | /usr/bin/age -r "$pub" -o "$tmp/smoke.age"
  plain="$(/usr/bin/age --decrypt --identity "$tmp/smoke.key" "$tmp/smoke.age")"
  test "$plain" = "saintvision-age-smoke"; echo "AGE_ROUNDTRIP_OK"'; echo rc=$?
hr "second attempt when age is already installed"; apt-get -s install age | tail -2
hr "7-2 checks while age is STILL installed"
( ! command -v age >/dev/null
! command -v age-keygen >/dev/null
! test -e /usr/bin/age
dpkg -s age 2>&1 | grep -qE 'not installed|deinstall' || true
echo "AGE_PURGE_CONFIRMED" )
bash -euo pipefail -c '! command -v age >/dev/null; ! test -e /usr/bin/age; echo "STILL PRINTED UNDER set -e"'; echo rc=$?
hr "cd placeholder"; bash -c 'cd <반입-폴더>
echo after' 2>&1
hr "baseline: container visibility and what each restart changes"
docker run -d --name n1 --restart unless-stopped alpine:3 sleep infinity >/dev/null; sudo useradd -m plain 2>/dev/null
snap() { systemctl show docker -p ActiveEnterTimestamp -p MainPID --no-pager; for c in $(docker ps -q 2>/dev/null); do docker inspect --format '{{.Name}} status={{.State.Status}} started={{.State.StartedAt}} restarts={{.RestartCount}}' "$c"; done; }
echo "user without docker rights sees:"; sudo -u plain bash -c 'docker ps -a --format "{{.Names}}" 2>/dev/null || true; for c in $(docker ps -q 2>/dev/null); do echo seen $c; done; echo "(end)"'
snap > a; c1=$(systemctl show containerd -p MainPID --value); sudo systemctl restart containerd; sleep 3; snap > b; echo "containerd pid $c1 -> $(systemctl show containerd -p MainPID --value); document check differs: $(cmp -s a b && echo NO || echo YES)"; diff a b
snap > a; docker restart -t 1 n1 >/dev/null; snap > b; echo "container restart: $(cmp -s a b && echo MISSED || echo caught)"
snap > a; sudo systemctl restart docker; sleep 3; snap > b; echo "docker restart: $(cmp -s a b && echo MISSED || echo caught)"
echo "missing unit:"; systemctl show nosuch-xyz -p ActiveEnterTimestamp -p MainPID --no-pager || echo NOT_PRESENT
docker rm -f n1 >/dev/null
hr "a candidate age that adds one package and removes another"
sudo NEEDRESTART_MODE=l apt-get remove --purge -y age >/dev/null; mkdir -p repo; cd repo
mk() { mkdir -p p/DEBIAN; printf 'Package: %s\nVersion: %s\nArchitecture: all\nMaintainer: t <t@example.invalid>\nDescription: t\n%s' "$1" "$2" "${3:-}" > p/DEBIAN/control; dpkg-deb -b p "$1_$2.deb" >/dev/null; rm -r p; }
mk trial-victim 1; mk trial-extra 1; mk age 99 $'Depends: trial-extra\nConflicts: trial-victim\n'
sudo dpkg -i trial-victim_1.deb >/dev/null; dpkg-scanpackages . 2>/dev/null > Packages; echo "deb [trusted=yes] file:$PWD ./" | sudo tee /etc/apt/sources.list.d/trial.list >/dev/null; sudo apt-get update -qq 2>/dev/null
apt-get -s install age | grep -E '^(Inst|Remv)|upgraded'
bash "$HERE/gate.sh" plan-install; echo "gate rc=$? (must be non-zero)"
sudo NEEDRESTART_MODE=l apt-get install -y age | tail -3; echo "document command rc=${PIPESTATUS[0]}"; dpkg-query -W trial-victim trial-extra age 2>&1
sudo apt-get remove --purge -y age trial-extra >/dev/null; sudo rm /etc/apt/sources.list.d/trial.list; sudo apt-get update -qq; cd ..
hr "proposed gate: install, repeat, remove, repeat"
for a in install install remove remove; do bash "$HERE/gate.sh" $a; echo "$a rc=$?"; done
LANG=ko_KR.UTF-8 LC_ALL=ko_KR.UTF-8 bash "$HERE/gate.sh" install; echo "Korean rc=$?"
hr links
for u in https://packages.ubuntu.com/{resolute/age,resolute/amd64/age/download,noble-updates/age,noble/age,noble-updates/amd64/age/download,noble/amd64/age/filelist,jammy-updates/age} https://ubuntu.com/server/docs/package-management https://manpages.ubuntu.com/manpages/noble/en/man1/needrestart.1.html https://c2sp.org/age https://age-encryption.org/v1 https://github.com/FiloSottile/age/releases; do curl -sL -m 30 -o p.html -w "%{http_code} %{errormsg} $u -> %{url_effective}" "$u"; echo " | $(grep -oE '<h1>[^<]*' p.html | head -1) MODE=$(grep -c NEEDRESTART_MODE p.html)"; done
