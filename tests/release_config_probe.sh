#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]]
umask 077
mkdir -p dist
report="$PWD/dist/config.txt"
record() { echo "$*" | tee -a "$report"; }
private=$(mktemp -d)
(umask 022; git worktree add --detach "$private/product" "$PRODUCT")
cd "$private/product"
record "source=$PRODUCT harness=$GITHUB_SHA isolated configuration probes, no login or Git calls"
docker build -q -t rehearsal-backend -f deploy/Dockerfile.backend . > "$private/build"
image=$(docker image inspect --format '{{.Id}}' rehearsal-backend)
record "backend=$image"
export BUNDLE="$private/bundle"
mkdir "$BUNDLE"
openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=fixture -days 1 -keyout "$BUNDLE/client.key" -out "$BUNDLE/client.pem" 2>/dev/null
openssl genpkey -algorithm ED25519 -out "$BUNDLE/sign.key"
openssl genpkey -algorithm ED25519 -out "$BUNDLE/renew.key"
cp "$BUNDLE/client.key" "$BUNDLE/worker.key"
cp "$BUNDLE/client.pem" "$BUNDLE/worker.pem"
PYTHONPATH=services/control-plane/src:src:tests python - <<'PY'
from jwt_support import jwt_fixture
from pathlib import Path
from uuid import uuid4
import os,json
p=Path(os.environ['BUNDLE'])
tenant=str(uuid4())
jwt=jwt_fixture(p,tenant)
root='/run/saintvision/'
w='/run/saintvision-worker/'
profile=json.loads(Path('deploy/release/training-profile.example.json').read_text())
profile['images']=['sha256:'+'1'*64]
api=dict(identity=dict(tenant_id=tenant,issuer=jwt.issuer,audience=jwt.audience,client_ids=['synthetic-web'],jwks_file=root+'jwks.json'),
         workspace=dict(workingRoot='/var/lib/saintvision/working',snapshotObjectRoot='/var/lib/saintvision/objects',restoreRoot='/var/lib/saintvision/restore',
                        signingKeyFile=root+'sign.key',nodeId='nod_01MB5MGPV8QWE1KAHV0YANZ4H2',resources={'cpu':'cpu','memory':'memory'},
                        profile=profile,policyVersion='journey-policy:1',tls=dict(ca_file=root+'client.pem',certificate_file=root+'client.pem',key_file=root+'client.key')))
(p/'api.json').write_text(json.dumps(api))
worker=dict(tenantId=tenant,tls=dict(ca_file=w+'worker.pem',certificate_file=w+'worker.pem',key_file=w+'worker.key'))
for name,patch in [('minimal',{}),('lanes',dict(lanes=dict(execution=2,control=5))),('renewal',dict(renewal=dict(keyFiles=[w+'renew.key'],policyVersions=['journey-policy:1'],profileVersions=[profile['version']])))]:
 (p/name).write_text(json.dumps({**worker,**patch}))
PY
for mode in minimal lanes renewal; do
  cp "$BUNDLE/$mode" "$BUNDLE/worker.json"
  rc=0
  python tools/prepare_server_config.py --image "$image" --directory "$BUNDLE" --volume "api-$mode" --worker-volume "worker-$mode" > "$private/result" 2>&1 || rc=$?
  record "prepare_server_config $mode exit=$rc"
  if [[ $mode == minimal && $rc != 0 ]]; then
    docker run --rm --network none "$image" python -c 'import inv.worker,inv.identity,inv.node_transport'
    record 'minimal refused'
  fi
done
docker run --rm --network none --read-only --user 65532:65532 "$image" python -c '
import os,json
config=dict(workingRoot="/var/lib/saintvision/working",snapshotObjectRoot="/var/lib/saintvision/objects",restoreRoot="/var/lib/saintvision/restore")
for key in ["workingRoot","snapshotObjectRoot","restoreRoot"]:
 p=config[key]
 print(key,"exists",os.path.isdir(p),"writable",os.access(p,os.W_OK))
'| tee -a "$report"
docker compose version
