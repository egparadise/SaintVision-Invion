docker inspect --type container --format '{{.Image}}' saintvision-minio
docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$(docker inspect --type container --format '{{.Image}}' saintvision-minio)"
