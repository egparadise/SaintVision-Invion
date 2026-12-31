# Exercise the exact submitted script on a disposable machine. Run as an ordinary user with sudo.
set -uo pipefail
S=$(dirname "$(readlink -f "$0")")/age_install.sh
echo "f19b6c1f802f345491724fa226ce6ce6a40d33b65381123aeb35cd7c10f80451  $S" | sha256sum -c - || exit 1
. /etc/os-release; echo "### $PRETTY_NAME"; dpkg-query -W apt needrestart sudo sudo-rs gpgv sqv ubuntu-keyring 2>/dev/null
fails=0; w=$(mktemp -d); chmod 755 "$w"; P=/var/lib/saintvision-age-install/pending; SRC=/etc/apt/sources.list.d/ubuntu.sources; cp "$SRC" "$w/ubuntu.sources"
run() { bash "$S" "$@"; }
t() { local want=$1 text=$2 name=$3 out rc; shift 3; out=$("$@" 2>&1); rc=$?
  if [ $rc = "$want" ] && grep -qF -- "$text" <<<"$out"; then echo "ok   $name rc=$rc | $(tail -1 <<<"$out")"
  else fails=$((fails+1)); echo "FAIL $name rc=$rc want=$want/$text"; tail -8 <<<"$out"; fi; }
note() { local name=$1 out rc; shift; out=$("$@" 2>&1); rc=$?; echo "note $name rc=$rc | $(tail -1 <<<"$out")"; }
hook() { echo "$1" | sudo tee /etc/apt/apt.conf.d/zz-trial >/dev/null; }
unhook() { sudo rm -f /etc/apt/apt.conf.d/zz-trial; }
age() { dpkg-query -W -f='${db:Status-Status}' age 2>/dev/null; }
reset() { unhook; sudo systemctl start docker; sudo docker start n1 >/dev/null; sudo rm -rf "$P"; sudo dpkg --purge age >/dev/null 2>&1; }
src() { sudo cp "$w/ubuntu.sources" "$SRC"; [ $# = 0 ] || sudo sed -i "$1" "$SRC"; sudo apt-get update -qq 2>&1 | tail -2; }
sudo docker run -d --name n1 alpine:3 sleep infinity >/dev/null; sudo docker run --name n2 alpine:3 true
[ "$(sudo docker ps -aq | wc -l)" -ge 2 ] || { echo "no test containers"; exit 1; }
reset

echo "--- sources"
for u in http://kr.archive.ubuntu.com/ubuntu http://mirror.kakao.com/ubuntu; do src "s#^URIs:.*#URIs: $u#"; t 0 PLAN_ONLINE_OK "mirror $u" run plan-online; done
printf 'http://kr.archive.ubuntu.com/ubuntu/\tpriority:1\nhttp://archive.ubuntu.com/ubuntu/\tpriority:2\n' | sudo tee /etc/apt/trial-mirrors.txt >/dev/null
src "s#^URIs:.*#URIs: mirror+file:/etc/apt/trial-mirrors.txt#"; t 0 PLAN_ONLINE_OK mirror-list run plan-online
src '/^URIs:/a Trusted: yes'; t 1 STOP ubuntu-source-trusted-yes run plan-online
src "s#^URIs:.*#URIs: http://archive.ubuntu.com/ubuntu/#"; sudo cp "$SRC" "$w/ubuntu.sources"
arch=$(dpkg --print-architecture)
mk() { rm -rf "$w/p" "$w/$1"; mkdir -p "$w/p/DEBIAN" "$w/$1"; printf 'Package: %s\nVersion: %s\nArchitecture: %s\nMaintainer: t <t@example.invalid>\nDescription: t\n%s' "${5:-age}" "$2" "$3" "${4:-}" > "$w/p/DEBIAN/control"; dpkg-deb -b "$w/p" "$w/$1/${5:-age}_$2_$3.deb" >/dev/null; }
pk() { (cd "$1"; f=$(ls *.deb); dpkg-deb -f "$f"; echo "Filename: $2$f"; echo "Size: $(stat -c %s "$f")"; echo "SHA256: $(sha256sum "$f" | cut -d' ' -f1)"); }
list() { echo "$1" | sudo tee /etc/apt/sources.list.d/trial.list >/dev/null; sudo apt-get update -qq 2>&1 | tail -2; }
unlist() { sudo rm /etc/apt/sources.list.d/trial.list; sudo apt-get update -qq; }
mk repo 99 "$arch"; pk "$w/repo" ./ > "$w/Packages"; mv "$w/Packages" "$w/repo/"
list "deb [trusted=yes] file:$w/repo ./"; t 1 STOP unsigned-trusted-repo-offers-age run install-online; unlist
# A repository which claims to be Ubuntu, correctly signed by a key which is not Ubuntu's
export GNUPGHOME=$w/gpg; mkdir -m 700 "$GNUPGHOME"; gpg --batch -q --passphrase '' --quick-gen-key t@example.invalid ed25519 sign never 2>/dev/null
d=$w/fake/dists/$VERSION_CODENAME; mkdir -p "$d/universe/binary-$arch"; cp "$w"/repo/*.deb "$w/fake/"; pk "$w/repo" "" > "$d/universe/binary-$arch/Packages"
( cd "$d"; f=universe/binary-$arch/Packages; printf 'Origin: Ubuntu\nLabel: Ubuntu\nSuite: %s\nCodename: %s\nVersion: 1\nDate: %s\nArchitectures: %s\nComponents: universe\nSHA256:\n %s %s %s\n' "$VERSION_CODENAME" "$VERSION_CODENAME" "$(LC_ALL=C date -u '+%a, %d %b %Y %H:%M:%S UTC')" "$arch" "$(sha256sum $f | cut -d' ' -f1)" "$(stat -c %s $f)" "$f" > Release; gpg --batch -q --clearsign -o InRelease Release )
gpg --export > "$w/fake.gpg"; chmod -R a+rX "$w/fake" "$w/fake.gpg"
list "deb [signed-by=$w/fake.gpg] file:$w/fake $VERSION_CODENAME universe"; LC_ALL=C apt-cache policy age | sed -n '3p;5,7p'
t 1 "signature verification failed" ubuntu-lookalike-other-key run plan-online; unlist
mk other 1 "$arch" "" trialtool; pk "$w/other" ./ > "$w/Packages"; mv "$w/Packages" "$w/other/"
list "deb [trusted=yes] file:$w/other ./"; note unrelated-local-repo-trusted run plan-online; unlist
hook 'Acquire::Check-Valid-Until "false";'; note check-valid-until-off run plan-online; unhook
echo "     indextargets:"; apt-get indextargets --format '$(CREATED_BY)|$(REPO_URI)|$(SUITE)|$(COMPONENT)|$(ARCHITECTURE)|$(FILENAME)' 2>&1 | grep -E 'Packages\|.*universe' | head -3

echo "--- ordinary use"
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
sha=$(sha256sum "$w"/b/age_*.deb | cut -d' ' -f1); sum() { sha256sum "$w/$1"/*.deb | cut -d' ' -f1; }
nonet() { sudo unshare -n sudo -u "$(id -un)" bash "$S" "$@"; }
sudo unshare -n ip -br link | sed 's/^/     offline interfaces: /'
t 0 PLAN_OFFLINE_OK plan-offline-no-network nonet plan-offline "$w/b" "$sha"
t 1 "SHA-256 mismatch" offline-wrong-sha run plan-offline "$w/b" "$(printf 0%.0s {1..64})"
t 0 AGE_INSTALL_OFFLINE_OK install-offline-no-network nonet install-offline "$w/b" "$sha"
t 0 ALREADY_INSTALLED install-offline-again nonet install-offline "$w/b" "$sha"
t 0 AGE_REMOVE_OK remove-offline nonet remove
mk dep 98 "$arch" $'Depends: cowsay\n'; t 1 "more than age" offline-adds-package run plan-offline "$w/dep" "$(sum dep)"
mk arch 98 arm64; t 1 "architecture mismatch" offline-wrong-arch run plan-offline "$w/arch" "$(sum arch)"
sudo dpkg -i "$w"/repo/*.deb >/dev/null; t 1 STOP newer-version-present run install-online; reset
mk old 0.1 "$arch"; sudo dpkg -i "$w"/old/*.deb >/dev/null; t 1 "differs from expected" older-version-present run install-online; reset

echo "--- failures after apt-get has started"
R="DO NOT RE-RUN"
hook 'DPkg::Post-Invoke {"docker restart -t 0 n1 >/dev/null";};'; t 1 "$R" container-restarted run install-online; unhook; t 1 "container changed" container-restarted-again run install-online; reset
hook 'DPkg::Post-Invoke {"systemctl restart containerd";};'; t 1 "$R" containerd-restarted run install-online; unhook; t 1 "restarted" containerd-restarted-again run install-online; reset
hook 'DPkg::Post-Invoke {"docker restart -t 0 n1 >/dev/null; false";};'; t 1 "container changed" restart-and-apt-error run install-online; reset
hook 'DPkg::Post-Invoke {"systemctl stop docker.socket docker";};'; t 2 "$R" docker-stopped-during run install-online; unhook; t 2 "$R" docker-stopped-again run install-online; sudo systemctl start docker; t 1 "$R" docker-back-again run install-online; reset
hook 'DPkg::Post-Invoke {"false";};'; t 1 "$R" apt-error-only run install-online; unhook; echo "     age=$(age) pending: $(sudo ls "$P" | tr '\n' ' ')"
for a in install-online plan-online verify remove; do t 1 "unfinished prior" "apt-error then $a" run $a; done; t 1 "unfinished prior" "apt-error then install-offline" run install-offline "$w/b" "$sha"
sudo rm -rf "$P"; t 0 AGE_VERIFY_OK verify-after-manual-clearing run verify; t 0 ALREADY_INSTALLED install-after-manual-clearing run install-online
hook 'DPkg::Post-Invoke {"false";};'; t 1 "$R" remove-apt-error run remove; unhook; t 1 "unfinished prior" remove-apt-error-again run remove; reset
hook 'DPkg::Post-Invoke {"sleep 6";};'; bash "$S" install-online >/dev/null 2>&1 & k=$!; for i in $(seq 60); do sudo test -d "$P" && break; sleep .5; done; sleep 1; kill -9 $k; wait $k 2>/dev/null; echo "     killed rc=$? pending=$(sudo ls "$P" 2>/dev/null | wc -l)"; sleep 8; unhook
if [ "$(sudo ls "$P" 2>/dev/null | wc -l)" = 4 ]; then t 1 "unfinished prior" killed-then-again run install-online; else echo "NOT OBSERVED killed during apt-get"; fi; reset
sudo python3 -c 'import fcntl,time; f=open("/var/lib/dpkg/lock-frontend","w"); fcntl.lockf(f,fcntl.LOCK_EX); time.sleep(12)' & sleep 1
note package-manager-busy run install-online; wait; echo "     age=[$(age)]"; note package-manager-free-again run install-online; reset
sudo systemctl stop docker.socket docker; t 2 UNKNOWN docker-unreadable-before run install-online; echo "     age=[$(age)] pending=$(sudo ls "$P" 2>/dev/null | wc -l)"; reset
echo "### failures=$fails"; [ $fails = 0 ]
