docker compose -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml config --quiet &&
docker compose -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml up -d
