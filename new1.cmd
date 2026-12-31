bash -euo pipefail -c '
  expected_sha="${1:?최종 SHA 미지정}"
  test -f evidence.json
  test ! -L evidence.json
  test -f workload-image.tar
  test ! -L workload-image.tar
  test "$(jq -er .revision evidence.json)" = "$expected_sha"
  printf "%s  %s\n" "$(jq -er .archive evidence.json)" "workload-image.tar" | sha256sum -c -
  tag="$(jq -er .tag evidence.json)"
  docker load -i workload-image.tar
  docker image inspect "$tag" --format "{{.Id}} {{json .Config.Labels}} {{json .Config.Entrypoint}} {{json .Config.User}} {{json .Config.Volumes}}"
' _ 'testsha'
