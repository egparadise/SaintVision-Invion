set -uo pipefail
mkdir repo; cd repo
mk() { mkdir -p p/DEBIAN; printf 'Package: %s\nVersion: %s\nArchitecture: all\nMaintainer: t <t@example.invalid>\nDescription: t\n%s' "$1" "$2" "${3:-}" > p/DEBIAN/control; dpkg-deb -b p "$1_$2.deb" >/dev/null; rm -r p; }
try() { dpkg-scanpackages -m . 2>/dev/null > Packages; sudo apt-get update -qq 2>/dev/null; echo "== $1"; apt-get -s install age | grep -E '^(Inst|Remv)|upgraded'; bash "$HERE/gate.sh" install; echo "gate rc=$?"; dpkg-query -W age 2>&1 | tail -1; }
echo "deb [trusted=yes] file:$PWD ./" | sudo tee /etc/apt/sources.list.d/trial.list >/dev/null
mk trial-extra 1; mk age 98 $'Depends: trial-extra\n'; try "adds a package"
mk trial-old 1; sudo dpkg -i trial-old_1.deb >/dev/null; mk trial-old 2; mk age 99 $'Depends: trial-old (>= 2)\n'; try "upgrades a package"
rm age_*.deb; sudo rm /etc/apt/sources.list.d/trial.list; sudo apt-get update -qq
echo "== a container restarts during the installation"
docker run -d --name n1 alpine:3 sleep infinity >/dev/null 2>&1; echo 'DPkg::Post-Invoke {"docker restart -t 0 n1 || true";};' | sudo tee /etc/apt/apt.conf.d/zz-trial >/dev/null
bash "$HERE/gate.sh" install; echo "gate rc=$?"; sudo rm /etc/apt/apt.conf.d/zz-trial; bash "$HERE/gate.sh" remove; echo "gate rc=$?"
