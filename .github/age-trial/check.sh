# Exercise the exact submitted script on a disposable machine. Run as an ordinary user with sudo.
set -uo pipefail
S=$(dirname "$(readlink -f "$0")")/age_install.sh
echo "c54ce83a3efa0d701a608140460f689369cf789643bf94cba6c4b1c1fea69df4  $S" | sha256sum -c - || exit 1
. /etc/os-release; echo "### $PRETTY_NAME"; dpkg-query -W needrestart sudo sudo-rs 2>/dev/null
fails=0; w=$(mktemp -d); chmod 755 "$w"
t() { local want=$1 text=$2 name=$3 out rc; shift 3; out=$("$@" 2>&1); rc=$?
  if [ $rc = "$want" ] && grep -qF -- "$text" <<<"$out"; then echo "ok   $name rc=$rc | $(tail -1 <<<"$out")"
  else fails=$((fails+1)); echo "FAIL $name rc=$rc want=$want/$text"; tail -8 <<<"$out"; fi; }
state() { echo "     state: age=$(dpkg-query -W -f='${db:Status-Status}' age 2>/dev/null) n1=$(sudo docker inspect -f '{{.State.Status}}' n1 2>&1 | tail -1)"; }
hook() { echo "$1" | sudo tee /etc/apt/apt.conf.d/zz-trial >/dev/null; }
unhook() { sudo rm -f /etc/apt/apt.conf.d/zz-trial; }
clean() { sudo dpkg --purge age >/dev/null 2>&1; }
clean; sudo docker run -d --name n1 alpine:3 sleep infinity >/dev/null; sudo docker run --name n2 alpine:3 true
[ "$(sudo docker ps -aq | wc -l)" -ge 2 ] || { echo "no test containers"; exit 1; }
run() { bash "$S" "$@"; }
t 0 PLAN_ONLINE_OK plan-online run plan-online
t 0 PLAN_ONLINE_OK plan-online-korean env LANG=ko_KR.UTF-8 LC_ALL=ko_KR.UTF-8 LANGUAGE=ko bash "$S" plan-online
t 0 AGE_INSTALL_ONLINE_OK install-online run install-online
t 0 ALREADY_INSTALLED install-online-again run install-online
t 0 AGE_VERIFY_OK verify run verify
sudo cp -a /usr/bin/age-keygen "$w/keep"; echo x | sudo tee -a /usr/bin/age-keygen >/dev/null; echo "     dpkg --verify: $(dpkg --verify age; echo rc=$?)"
t 1 STOP verify-changed-binary run verify
t 1 STOP install-again-changed-binary run install-online; sudo cp -a "$w/keep" /usr/bin/age-keygen
t 0 AGE_REMOVE_OK remove run remove
t 0 ALREADY_REMOVED remove-again run remove
t 1 STOP verify-when-absent run verify
t 0 AGE_FETCH_OFFLINE_OK fetch-offline run fetch-offline "$w/b"
sha=$(sha256sum "$w"/b/age_*.deb | cut -d' ' -f1)
nonet() { sudo unshare -n sudo -u "$(id -un)" bash "$S" "$@"; }
sudo unshare -n ip -br link | sed 's/^/     offline interfaces: /'
t 0 PLAN_OFFLINE_OK plan-offline-no-network nonet plan-offline "$w/b" "$sha"
t 1 "SHA-256 mismatch" offline-wrong-sha run plan-offline "$w/b" "$(printf 0%.0s {1..64})"
t 0 AGE_INSTALL_OFFLINE_OK install-offline-no-network nonet install-offline "$w/b" "$sha"
t 0 ALREADY_INSTALLED install-offline-again nonet install-offline "$w/b" "$sha"
t 0 AGE_REMOVE_OK remove-offline nonet remove
mk() { rm -rf "$w/p" "$w/$1"; mkdir -p "$w/p/DEBIAN" "$w/$1"; printf 'Package: age\nVersion: %s\nArchitecture: %s\nMaintainer: t <t@example.invalid>\nDescription: t\n%s' "$2" "$3" "${4:-}" > "$w/p/DEBIAN/control"; dpkg-deb -b "$w/p" "$w/$1/age_$2_$3.deb" >/dev/null; }
arch=$(dpkg --print-architecture)
mk dep 98 "$arch" $'Depends: cowsay\n'; t 1 "more than age" offline-adds-package run plan-offline "$w/dep" "$(sha256sum "$w"/dep/*.deb | cut -d' ' -f1)"
mk arch 98 arm64; t 1 "architecture mismatch" offline-wrong-arch run plan-offline "$w/arch" "$(sha256sum "$w"/arch/*.deb | cut -d' ' -f1)"
mk repo 99 "$arch"; (cd "$w/repo"; f=$(ls *.deb); { dpkg-deb -f "$f"; echo "Filename: ./$f"; echo "Size: $(stat -c %s "$f")"; echo "SHA256: $(sha256sum "$f" | cut -d' ' -f1)"; } > Packages)
echo "deb [trusted=yes] file:$w/repo ./" | sudo tee /etc/apt/sources.list.d/trial.list >/dev/null; sudo apt-get update -qq 2>/dev/null
t 1 "non-official APT origin" foreign-origin run install-online
sudo rm /etc/apt/sources.list.d/trial.list; sudo apt-get update -qq
sudo dpkg -i "$w"/repo/*.deb >/dev/null; t 1 STOP newer-version-present run install-online; clean
mk old 0.1 "$arch"; sudo dpkg -i "$w"/old/*.deb >/dev/null; t 1 "differs from expected" older-version-present run install-online; clean
hook 'DPkg::Post-Invoke {"docker restart -t 0 n1 >/dev/null";};'; t 1 "DO NOT RE-RUN" container-restarted run install-online; unhook; clean
hook 'DPkg::Post-Invoke {"systemctl restart containerd";};'; t 1 "DO NOT RE-RUN" containerd-restarted run install-online; unhook; clean
sudo systemctl start docker; sudo docker start n1 >/dev/null
sudo systemctl stop docker.socket docker; t 2 UNKNOWN docker-unreadable run install-online; echo "     age after: [$(dpkg-query -W -f='${db:Status-Status}' age 2>/dev/null)]"
sudo systemctl start docker; sudo docker start n1 >/dev/null; sleep 1
echo "--- results reported only, not judged"
hook 'DPkg::Post-Invoke {"docker restart -t 0 n1 >/dev/null; false";};'; echo "restart AND apt error:"; run install-online; echo "rc=$?"; unhook; state; echo "again:"; run install-online; echo "rc=$?"; clean
hook 'DPkg::Post-Invoke {"systemctl stop docker.socket docker";};'; echo "docker stopped during installation:"; run install-online; echo "rc=$?"; unhook; state; echo "again:"; run install-online; echo "rc=$?"
echo "### failures=$fails"; [ $fails = 0 ]
