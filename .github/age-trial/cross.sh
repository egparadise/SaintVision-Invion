set -euo pipefail
mkdir -p x; chmod 777 x
for r in 24.04 26.04; do printf 'FROM ubuntu:%s\nRUN apt-get update -qq && apt-get install -y -qq age >/dev/null && apt-get clean\n' $r | docker build -q -t age:$r - >/dev/null; done
for p in "24.04 26.04" "26.04 24.04"; do set -- $p; rm -f x/*
  docker run --rm -v $PWD/x:/x age:$2 sh -c 'age-keygen -o /x/k 2>/dev/null; age-keygen -y /x/k > /x/pub; chmod 644 /x/k'
  head -c 300000 /dev/urandom > x/plain
  docker run --rm -v $PWD/x:/x age:$1 sh -c 'age --version; age -r "$(cat /x/pub)" -o /x/c /x/plain; chmod 644 /x/c'
  docker run --rm -v $PWD/x:/x age:$2 sh -c 'age --version; age --decrypt --identity /x/k /x/c | cmp - /x/plain'; echo "CROSS_OK $1 -> $2"; done
for r in 24.04 26.04; do echo "=== offline $r"; rm -rf off; mkdir off; chmod 777 off
  docker run --rm -v $PWD/off:/w -w /w ubuntu:$r bash -c 'set -euo pipefail; mkdir -p ./age-offline-bundle; cd ./age-offline-bundle; apt-get update -qq; apt-cache depends age; apt-cache show age | grep -E "^(Version|Depends|SHA256):" | tee age-apt-metadata.txt; apt-get download age; sha256sum age_*.deb | tee age-deb.sha256; chmod -R a+rwX .' 2>&1 | grep -v '^debconf'
  docker run --rm --network none -v $PWD/off/age-offline-bundle:/w -w /w ubuntu:$r bash -c 'sha256sum -c age-deb.sha256; dpkg-deb -I ./age_*.deb | grep -E "^\s*(Package|Version|Architecture|Depends):"; apt-get -s install --no-download ./age_*.deb | tail -4; NEEDRESTART_MODE=l apt-get install --no-download -y ./age_*.deb 2>&1 | tail -3; age --version; echo again; apt-get -s install --no-download ./age_*.deb | tail -2' || echo "OFFLINE FAILED $r"
done
