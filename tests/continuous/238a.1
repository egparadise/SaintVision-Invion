(
set -euo pipefail
exec </dev/null
export LC_ALL=C
[[ $(dpkg --print-architecture) == amd64 && -z $(ls -A) ]]
grep -qx 'VERSION_CODENAME=noble' /etc/os-release
opts=(-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources -o Dir::Etc::sourceparts=-)
apt-get "${opts[@]}" -o APT::Update::Error-Mode=any update
apt-get "${opts[@]}" download postgresql-client-16
set -- ./postgresql-client-16_*_amd64.deb
[[ $# == 1 && -f $1 ]]
v=$(dpkg-deb -f "$1" Version)
hash=$(apt-cache "${opts[@]}" show "postgresql-client-16=$v" | awk '/^SHA256: /{print $2}' | sort -u)
[[ $hash =~ ^[0-9a-f]{64}$ ]]
printf '%s  %s\n' "$hash" "$1" | sha256sum -c -
printf 'SIGNED_LIST_MATCH %s %s\n' "$v" "$hash"
)
