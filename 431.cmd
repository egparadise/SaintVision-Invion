test "$(jq -r .revision evidence.json)" = "testsha"
test "$(sha256sum workload-image.tar | cut -d' ' -f1)" = "$(jq -r .archive evidence.json)"
