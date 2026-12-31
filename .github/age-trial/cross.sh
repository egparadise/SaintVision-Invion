set -uo pipefail
for r in 24.04 26.04; do rm -rf off; mkdir off; chmod 777 off
  docker run --rm -v $PWD/off:/w -w /w ubuntu:$r bash -c 'apt-get update -qq; apt-get download age 2>/dev/null; chmod a+r *' 
  for how in './age_*.deb --no-download' '$PWD/age_*.deb --no-download' './age_*.deb'; do
    docker run --rm --network none -v $PWD/off:/w -w /w ubuntu:$r bash -c "apt-get install -y $how >/tmp/o 2>&1; echo \"$r [\$0] rc=\$? \$(age --version 2>&1 | tail -1) \$(grep ^E: /tmp/o)\"" "$how"; done; done
