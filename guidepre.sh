bash -s <<'EOF'
set -euo pipefail
cd $LAB/program/bundle || { echo "중단: 프로그램 폴더 없음"; exit 1; }
tr -d '\r' < $LAB/program/manifest | sha256sum -c -
findmnt -T $LAB/backup -o SOURCE,FSTYPE,TARGET
stat -c '%u:%a' $LAB/backup
df -h $LAB/backup
curl --noproxy '*' -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/readyz
docker ps -a --filter volume=fixture --format '{{.Names}} {{.Status}}'
du --apparent-size -sb /etc/hostname
d=$(mktemp -d)
rc=0
out=$(lsof -nP +D "$d" 2>&1) || rc=$?
rmdir "$d"
if test -n "$out"; then printf '%s\n' "$out"; exit 1; fi
echo "lsof_code=$rc"
test "$rc" = 1
echo 사전확인_OK
EOF
