#!/bin/bash
# Synthetic single-tenant MinIO on loopback. The maintenance client has its own
# read-only config volume. No transfer or remote upload TLS is exercised.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]]
umask 077
writer=$(openssl rand -hex 9)
password=$(openssl rand -hex 20)
docker cp deploy/intranet/storage/product-policy.json saintvision-minio:/tmp/product.json
printf '%s\n%s\n' "$writer" "$password" | docker exec -i saintvision-minio sh -ec '
  export MC_HOST_local="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"
  read -r user; read -r pass
  mc mb local/saintvision-objects >/dev/null
  mc admin policy create local saintvision-product /tmp/product.json >/dev/null
  printf "%s\n%s\n" "$user" "$pass" | mc admin user add local >/dev/null
  mc admin policy attach local saintvision-product --user "$user" >/dev/null'
docker exec saintvision-postgres psql -X -U postgres -d saintvision -v ON_ERROR_STOP=1 -qc "INSERT INTO inv.user_upload_limits(tenant_id,max_bytes,max_active) VALUES('$FIXTURE_TENANT',1048576,1)"
sudo install -d -m755 /run/sv-upload-proof /etc/saintvision/upload
sudo cp -r deploy docker-compose.prod.yml /opt/saintvision/current/
sudo install -m644 tests/order-units/sv-* /etc/systemd/system/
sudo install -m700 tests/order-units/maintain.sh /etc/saintvision/upload/
sudo install -m644 "$PRIVATE/pilot/ca.pem" /etc/saintvision/upload/ca.pem
export INV_OBJECT_STORE_ENDPOINT=http://127.0.0.1:9000 INV_OBJECT_STORE_BUCKET=saintvision-objects INV_OBJECT_STORE_PREFIX=saintvision/product INV_OBJECT_STORE_ACCESS_KEY_ID="$writer"
export INV_UPLOAD_CA_BUNDLE=/etc/saintvision/upload/ca.pem INV_UPLOAD_PROOF_DIR=/run/sv-upload-proof INV_UPLOAD_TLS=1 INV_CONFIG_VOLUME=order_maintenance
WRITER_SECRET="$password" python - <<'PY'
from pathlib import Path
import os,json,shlex
d=Path(os.environ["PRIVATE"])
for file,keys in [("audit","GITHUB_ACTIONS MINIO_IMAGE MINIO_ROOT_USER MINIO_ROOT_PASSWORD INV_OBJECT_STORE_ACCESS_KEY_ID INV_OBJECT_STORE_ENDPOINT INV_OBJECT_STORE_BUCKET INV_OBJECT_STORE_PREFIX"),("current","INV_RELEASE_COMPOSE_PROJECT INV_UPLOAD_TLS INV_UPLOAD_PROOF_DIR INV_UPLOAD_CA_BUNDLE INV_WEB_AUTH_CONFIG INV_BUSINESS_DSN INV_RUNTIME_DSN INV_RECOVERY_EPOCH POSTGRES_PASSWORD INV_MINIO_IMAGE MINIO_ROOT_USER MINIO_ROOT_PASSWORD INV_CONFIG_VOLUME INV_WORKER_CONFIG_VOLUME INV_POSTGRES_VOLUME INV_MINIO_VOLUME SAINTVISION_DEV_CERT_DIR")]:
    (d/(file+".env")).write_text("".join(k+"="+shlex.quote(os.environ[k])+"\n" for k in keys.split()))
store=dict(providerId="browser-ci",endpoint=os.environ["INV_OBJECT_STORE_ENDPOINT"],bucket="saintvision-objects",region="us-east-1",credentialFile="/run/saintvision/object-store.json",prefix="saintvision/product")
(d/"maint").mkdir()
(d/"maint/api.json").write_text(json.dumps(dict(identity=dict(tenant_id=os.environ["FIXTURE_TENANT"]),configurationReadiness=dict(objectStore=store))))
(d/"maint/object-store.json").write_text(json.dumps(dict(accessKeyId=os.environ["INV_OBJECT_STORE_ACCESS_KEY_ID"],secretAccessKey=os.environ["WRITER_SECRET"])))
PY
sudo install -m600 "$PRIVATE/current.env" "$PRIVATE/audit.env" /etc/saintvision/upload/
docker volume create order_maintenance >/dev/null
docker run --rm --network none -v "$PRIVATE/maint:/src:ro" -v order_maintenance:/dest postgres:16-alpine sh -ec 'cp /src/* /dest/; chown -R 65532:65532 /dest; chmod 600 /dest/*'
sudo systemctl daemon-reload
