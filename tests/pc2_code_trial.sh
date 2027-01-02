set -euo pipefail
if [[ $(python3 -c 'import sys;print(sys.version_info.minor)') != 14 ]]; then exit 0; fi
mkdir -p /opt/saintvision
cd /opt/saintvision
ln -s /lab repo
cp -r /lab/tools .
mkdir deploy
cp -r /lab/deploy/lan deploy/
cp -a /v venv
p=/src/tests/pc2_code_check.py
check() { /usr/bin/python3 -ISB "$p" "$1" root; }
key=$(check inventory | awk '/^INVENTORY_ONLY/{print $2}')
[[ $key =~ ^[a-f0-9]{64}$ ]]
check "$key"
check "$key"
echo "changed" >> tools/founding_prepare.py
if check "$key"; then exit 1; fi
echo 'changed tool rejected'
