bash -euo pipefail -c '
  expected_sha="${1:?최종 SHA 미지정}"
  test -f evidence.json
  test ! -L evidence.json
  test -f workload-image.tar
  test ! -L workload-image.tar
  test "$(jq -er .revision evidence.json)" = "$expected_sha"
  printf "%s  %s\n" "$(jq -er .archive evidence.json)" "workload-image.tar" | sha256sum -c -
  tag="$(jq -er .tag evidence.json)"
  image_id="$(jq -er .imageId evidence.json)"
  manifest="$(jq -er .manifest evidence.json)"
  docker load -i workload-image.tar
  loaded="$(docker image inspect "$tag" --format "{{.Id}}")"
  if test "$loaded" != "$image_id" && test "$loaded" != "$manifest"; then
    echo "적재한 이미지 ID가 evidence.json의 imageId·manifest와 다릅니다. 진행하지 않습니다." >&2
    exit 1
  fi
  docker image inspect "$tag" --format "{{.Id}} {{json .Config.Labels}} {{json .Config.Entrypoint}} {{json .Config.User}} {{json .Config.Volumes}}"
' _ 'testsha'
