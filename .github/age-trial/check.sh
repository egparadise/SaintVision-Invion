# Exercise the exact script on a disposable machine. Run as an ordinary user with sudo.
set -uo pipefail
S=$(dirname "$(readlink -f "$0")")/age_install.sh
echo "4add56077f3d5f16b480dd1a4f7e804a9729b7e834f183ecc3072ca24fff20ba  $S" | sha256sum -c - || exit 1
OLD=$(dirname "$S")/previous.sh; echo "970fb77d0330280df896f71ba319195da61180b7609abf1111e900c17fa07392  $OLD" | sha256sum -c - || exit 1
echo "### sha256 of the tested script, then of the previous one"; sha256sum "$S" "$OLD"
. /etc/os-release; C=$VERSION_CODENAME; arch=$(dpkg --print-architecture)
echo "### $PRETTY_NAME"; dpkg-query -W apt needrestart sudo sudo-rs 2>/dev/null
fails=0; w=$(mktemp -d); chmod 755 "$w"; P=/var/lib/age-install-unfinished; SRC=/etc/apt/sources.list.d/ubuntu.sources; cp "$SRC" "$w/ubuntu.sources"
run() { bash "$S" "$@"; }
t() { local want=$1 text=$2 name=$3 out rc; shift 3; out=$("$@" 2>&1); rc=$?
  if [ $rc = "$want" ] && grep -qF -- "$text" <<<"$out"; then echo "ok   $name rc=$rc | $(tail -1 <<<"$out")"
  else fails=$((fails+1)); echo "FAIL $name rc=$rc want=$want/$text"; tail -8 <<<"$out"; fi; }
is() { if [ "$2" = "$3" ]; then echo "ok   $1: [$3]"; else fails=$((fails+1)); echo "FAIL $1: [$3] want [$2]"; fi; }
age() { dpkg-query -W -f='${db:Status-Status}' age 2>/dev/null; }
rec() { sudo test -e "$P" && echo record || echo none; }
hook() { echo "$1" | sudo tee /etc/apt/apt.conf.d/zz-trial >/dev/null; }
unhook() { sudo rm -f /etc/apt/apt.conf.d/zz-trial; }
gone() { while pgrep -x apt-get >/dev/null; do sleep 1; done; sudo dpkg --purge age >/dev/null 2>&1; [ -z "$(age)" ] || { echo "trial could not remove age"; exit 1; }; sudo rm -f /usr/bin/age /usr/bin/age-keygen; }
reset() { unhook; sudo systemctl start docker; sudo docker start n1 >/dev/null; sudo rm -rf "$P"; gone; }
src() { sudo cp "$w/ubuntu.sources" "$SRC"; [ $# = 0 ] || sudo sed -i "$1" "$SRC"; }
list() { echo "$1" | sudo tee /etc/apt/sources.list.d/trial.list >/dev/null; }
unlist() { sudo rm -f /etc/apt/sources.list.d/trial.list; sudo apt-get update -qq; }
sudo docker run -d --name n1 alpine:3 sleep infinity >/dev/null; sudo docker run --name n2 alpine:3 true
is "test containers" 2 "$(sudo docker ps -aq --filter name=n1 --filter name=n2 | wc -l)"; reset

echo "--- ordinary use"
t 1 "usage" no-action run
t 1 "not installed" verify-when-absent run verify
t 0 AGE_INSTALL_OK new-install run install; is "record after success" none "$(rec)"
t 0 ALREADY_INSTALLED install-again run install
t 0 AGE_VERIFY_OK verify run verify
echo age-trial > "$w/in"; /usr/bin/age-keygen -o "$w/k" 2>/dev/null; is "encrypt and decrypt" age-trial "$(/usr/bin/age -r "$(/usr/bin/age-keygen -y "$w/k")" "$w/in" | /usr/bin/age -d -i "$w/k")"
sudo cp -a /usr/bin/age-keygen "$w/keep"; echo x | sudo tee -a /usr/bin/age-keygen >/dev/null
t 1 "files differ" changed-file-verify run verify; t 1 "files differ" changed-file-install run install
sudo rm /usr/bin/age-keygen; t 1 "files differ" missing-file-verify run verify; sudo cp -a "$w/keep" /usr/bin/age-keygen; t 0 AGE_VERIFY_OK restored-file run verify; reset
t 0 AGE_INSTALL_OK korean-locale env LANG=ko_KR.UTF-8 LC_ALL=ko_KR.UTF-8 LANGUAGE=ko bash "$S" install; reset
sudo apt-get clean; t 1 "internet connection" no-network sudo unshare -n sudo -u "$(id -un)" bash "$S" install; is "no-network leaves" "none," "$(rec),$(age)"; reset

echo "--- sources"
for u in http://kr.archive.ubuntu.com/ubuntu http://mirror.kakao.com/ubuntu; do src "s#^URIs:.*#URIs: $u#"; sudo apt-get clean; t 0 AGE_INSTALL_OK "mirror $u" run install; apt-cache policy age | grep -m1 http; reset; done
printf 'http://kr.archive.ubuntu.com/ubuntu/\tpriority:1\nhttp://archive.ubuntu.com/ubuntu/\tpriority:2\n' | sudo tee /etc/apt/trial-mirrors.txt >/dev/null
src "s#^URIs:.*#URIs: mirror+file:/etc/apt/trial-mirrors.txt#"; t 0 AGE_INSTALL_OK mirror-list run install; reset
src "s#^URIs:.*#URIs: http://archive.ubuntu.com/ubuntu/#"
mk() { rm -rf "$w/p"; mkdir -p "$w/p/DEBIAN" "$w/$1"; printf 'Package: %s\nVersion: %s\nArchitecture: %s\nMaintainer: t <t@example.invalid>\nDescription: t\n%s' "$2" "$3" "$arch" "${4:-}" > "$w/p/DEBIAN/control"; dpkg-deb -b "$w/p" "$w/$1/$2.deb" >/dev/null; }
pk() { dpkg-deb -f "$w/$1/$2.deb"; echo "Filename: ./$2.deb"; echo "Size: $(stat -c %s "$w/$1/$2.deb")"; echo "SHA256: $(sha256sum "$w/$1/$2.deb" | cut -d' ' -f1)"; }
mk tool trialtool 1; pk tool trialtool > "$w/tool/Packages"; mk bad age 99; pk bad age > "$w/bad/Packages"
list "deb [trusted=yes] file:$w/tool ./"; t 0 AGE_INSTALL_OK unrelated-trusted-repository run install; reset
list "deb file:$w/tool ./"; t 0 AGE_INSTALL_OK unrelated-unsigned-repository run install; reset
list "deb http://repo.example.invalid/x ./"; t 0 AGE_INSTALL_OK unrelated-unreachable-repository run install; reset
list "deb [trusted=yes] file:$w/bad ./"; t 1 "not one new age package from Ubuntu" other-origin-offers-age run install; is "after other origin" "none," "$(rec),$(age)"
hook 'APT::Get::AllowUnauthenticated "true"; Acquire::AllowInsecureRepositories "true";'; list "deb file:$w/bad ./"; sudo rm -rf /var/lib/apt/lists/*bad*; t 0 AGE_INSTALL_OK unsigned-repository-with-loose-setting run install; reset
# Signed repositories built here, with the label Ubuntu
export GNUPGHOME=$w/gpg; mkdir -m 700 "$GNUPGHOME"; gpg --batch -q --passphrase '' --quick-gen-key t@example.invalid ed25519 sign never 2>/dev/null; gpg --export > "$w/k.gpg"
fake() { local n=$1 suite=$2 d; d=$w/$n/dists/$suite; mk "$n" age 99 "${3:-}"; mkdir -p "$d/universe/binary-$arch"; pk "$n" age > "$d/universe/binary-$arch/Packages"
  ( cd "$d"; f=universe/binary-$arch/Packages; printf 'Origin: Ubuntu\nLabel: Ubuntu\nSuite: %s\nCodename: %s\nVersion: 1\nDate: %s\nArchitectures: %s\nComponents: universe\nSHA256:\n %s %s %s\n' "$suite" "$C" "$(LC_ALL=C date -u '+%a, %d %b %Y %H:%M:%S UTC')" "$arch" "$(sha256sum $f | cut -d' ' -f1)" "$(stat -c %s $f)" "$f" > Release; gpg --batch -q --clearsign -o InRelease Release ); chmod -R a+rX "$w/$n"; list "deb [signed-by=$w/k.gpg] file:$w/$n $suite universe"; }
fake back "$C-backports"; t 1 "not one new age package from Ubuntu" backports-candidate run install
fake extra "$C" $'Depends: cowsay\n'; t 1 "not one new age package from Ubuntu" plan-adds-a-package run install; unlist; reset

echo "--- failures"
after() { unhook; is "$1 record" record "$(rec)"; t 1 "DO NOT RE-RUN" "$1, install again" run install; t 1 "DO NOT RE-RUN" "$1, verify" run verify; }
hook 'DPkg::Post-Invoke {"docker restart -t 0 n1 >/dev/null";};'; t 1 "something other than age changed" container-restarted run install; after container-restarted; reset
hook 'DPkg::Post-Invoke {"systemctl restart containerd";};'; t 1 "something other than age changed" containerd-restarted run install; after containerd-restarted; reset
hook 'DPkg::Post-Invoke {"docker restart -t 0 n1 >/dev/null; false";};'; t 1 "something other than age changed" restart-and-apt-error run install; after restart-and-apt-error; reset
hook 'DPkg::Post-Invoke {"systemctl stop docker.socket docker";};'; t 1 "cannot be read. DO NOT" docker-stopped-during run install; after docker-stopped-during; reset
sudo dpkg -i "$w/tool/trialtool.deb" >/dev/null; hook 'DPkg::Post-Invoke {"DPKG_FRONTEND_LOCKED=1 dpkg --purge trialtool >/dev/null";};'; t 1 "something other than age changed" other-package-removed run install; after other-package-removed; reset
hook 'DPkg::Post-Invoke {"sleep 6";};'; bash "$S" install >/dev/null 2>&1 & k=$!; for i in $(seq 80); do sudo test -s "$P/before" && break; sleep .5; done; sleep 1.5; kill -9 $k; wait $k 2>/dev/null; echo "     apt-get still running: $(pgrep -xc apt-get)"; t 1 "DO NOT RE-RUN" "killed, again while apt-get runs" run install; while pgrep -x apt-get >/dev/null; do sleep 1; done; is "killed: age" installed "$(age)"; after killed; reset
hook 'DPkg::Post-Invoke {"false";};'; t 1 "apt-get failed with" apt-error-after-install run install; after apt-error-after-install
sudo head -c 200 "$P/before"; echo; sudo mv -T "$P" "$P.$(date +%s)"; t 0 AGE_VERIFY_OK "after moving the record, verify" run verify; t 0 ALREADY_INSTALLED "after moving the record, install" run install; reset
hook 'DPkg::Pre-Invoke {"false";};'; t 1 "Nothing was installed or changed" apt-error-before-install run install; unhook; is "apt-error-before leaves" "none," "$(rec),$(age)"; t 0 AGE_INSTALL_OK "apt-error-before, again" run install; reset
sudo python3 -c 'import fcntl,time; f=open("/var/lib/dpkg/lock-frontend","w"); fcntl.lockf(f,fcntl.LOCK_EX); time.sleep(15)' & sleep 1; t 0 AGE_INSTALL_OK waits-for-another-installation run install; wait; reset
sudo systemctl stop docker 2>/dev/null; t 1 "cannot be read. Nothing" docker-stopped-before run install; is "docker stays stopped" inactive "$(systemctl is-active docker)"; is "docker-stopped-before leaves" "none," "$(rec),$(age)"; reset

echo "--- the three problems found in review: the previous script shows each one, the new script does not"
NEW=$S; same="Nothing was installed or changed"; q=$(command -v dpkg-query); mkdir "$w/stub"
stub() { printf '#!/bin/bash\n%s\n' "$2" > "$w/stub/$1"; chmod 755 "$w/stub/$1"; }
nostub() { rm -f "$w"/stub/*; }
stubbed() { PATH="$w/stub:$PATH" bash "$S" "$@"; }
old_config() { mk conf age 0; mkdir -p "$w/p/etc"; echo x > "$w/p/etc/age-trial"; echo /etc/age-trial > "$w/p/DEBIAN/conffiles"; dpkg-deb -b "$w/p" "$w/conf/age.deb" >/dev/null; sudo dpkg -i "$w/conf/age.deb" >/dev/null; sudo dpkg --remove age >/dev/null; is "$1 starts with" config-files "$(age)"; }
# want: text, record, name, command
pair() { local text=$1 want=$2 name=$3; shift 3
  if [ $S = "$OLD" ]; then t 1 "$same" "previous: $name (problem seen)" "$@"; else t 1 "$text" "new: $name" "$@"; fi; is "$name record" "$want" "$(rec)"; }
for S in "$OLD" "$NEW"; do
  [ $S = "$OLD" ] && kept=none || kept=record
  # 1. apt fails after installing age, and asking dpkg about age alone fails with 2 from then on
  stub dpkg-query "[ \"\${@: -1}\" = age ] && $q -W age >/dev/null 2>&1 && exit 2; exec $q \"\$@\""
  hook 'DPkg::Post-Invoke {"false";};'; pair "and age changed. DO NOT RE-RUN" $kept "1 query fails after apt failed" stubbed install; nostub
  is "1 age is really there" installed "$(age)"; reset
  # 2. age leaves only its settings behind, and loses them while apt fails
  old_config 2; hook 'DPkg::Pre-Invoke {"DPKG_FRONTEND_LOCKED=1 dpkg --purge age >/dev/null; false";};'
  pair "and age changed. DO NOT RE-RUN" $kept "2 config-files became absent" run install; is "2 ends with" "" "$(age)"; reset
  # 3. apt fails with nothing changed, and the record cannot be removed
  stub sudo '[ "$1" = rm ] && exit 1; exec /usr/bin/sudo "$@"'
  hook 'DPkg::Pre-Invoke {"false";};'; pair "the record could not be removed. DO NOT RE-RUN" record "3 record cannot be removed" stubbed install; nostub; reset
done
S=$NEW
echo "--- queries that fail"
stub dpkg-query 'exit 2'; t 1 "the package list cannot be read. Nothing was installed" first-query-fails stubbed install; t 1 "the package list cannot be read" verify-query-fails stubbed verify; nostub; is "first-query-fails leaves" "none," "$(rec),$(age)"
stub dpkg-query "sudo test -e $P && exit 2; exec $q \"\$@\""; t 1 "cannot be read. DO NOT RE-RUN" query-fails-after-apt stubbed install; nostub; is "query-fails-after-apt record" record "$(rec)"; reset
old_config unchanged; hook 'DPkg::Pre-Invoke {"false";};'; t 1 "$same" config-files-unchanged run install; is "config-files-unchanged leaves" "none,config-files" "$(rec),$(age)"; unhook
t 0 AGE_INSTALL_OK install-over-config-files run install; reset
stub sudo '[ "$1" = rm ] && exit 1; exec /usr/bin/sudo "$@"'; t 1 "installed but the record could not be removed. DO NOT" record-stays-after-success stubbed install; nostub; is "record-stays-after-success record" record "$(rec)"
echo "--- README clean-up steps"
pgrep -x 'apt-get|dpkg'; is "pgrep when nothing runs" 1 $?
cp /bin/bash "$w/apt-get"; "$w/apt-get" -c "sleep 5; :" & sleep .5; pgrep -x 'apt-get|dpkg' >/dev/null; is "pgrep while apt-get runs" 0 $?; wait
pgrep -x '(' >/dev/null 2>&1; is "pgrep error is 2 or more" yes "$([ $? -ge 2 ] && echo yes)"
audit=$(sudo dpkg --audit); is "dpkg --audit code and output" "0," "$?,$audit"
sudo mv -T "$P" "$P.$(date +%s)"; t 0 ALREADY_INSTALLED "after clean-up, install" run install; reset
echo "### tested $(sha256sum "$S")"
echo "### failures=$fails"; [ $fails = 0 ]
