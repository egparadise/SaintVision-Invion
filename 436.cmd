docker load -i workload-image.tar
docker image inspect "$(jq -r .tag evidence.json)" --format '{{.Id}} {{json .Config.Labels}} {{json .Config.Entrypoint}} {{.Config.User}} {{json .Config.Volumes}}'
