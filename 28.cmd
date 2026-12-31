docker inspect --type container --format '{{.Image}}' fixture-container
docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$(docker inspect --type container --format '{{.Image}}' fixture-container)"
