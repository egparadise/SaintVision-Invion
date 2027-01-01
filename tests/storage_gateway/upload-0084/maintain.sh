#!/bin/bash
set -euo pipefail
set -a
. /etc/saintvision/upload/current.env
set +a
test "$INV_UPLOAD_TLS" = 1
test "$INV_UPLOAD_PROOF_DIR" = /run/sv-upload-proof
# Keep admin variables in the Compose resolver only. No published ports or new dependencies.
docker compose --project-name "$INV_RELEASE_COMPOSE_PROJECT" -f docker-compose.prod.yml \
  -f deploy/release/pc3-upload-client.compose.yml run --no-deps --pull never --rm -T control-plane python -B - <<'PY'
import json, os, subprocess, sys, tempfile
from pathlib import Path
try:
    cfg = json.loads(Path(os.environ["INV_API_CONFIG"]).read_bytes())
    store = cfg["configurationReadiness"]["objectStore"]
    assert not any(k in os.environ for k in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "store.json"
        path.write_text(json.dumps(store))
        result = subprocess.run([sys.executable, "-B", "tools/maintain_user_uploads.py",
                                 "--tenant", cfg["identity"]["tenant_id"],
                                 "--epoch", os.environ["INV_RECOVERY_EPOCH"], "--object-store", str(path)],
                                env=dict(os.environ, INV_DATABASE_URL=os.environ["INV_RUNTIME_DSN"]),
                                capture_output=True, timeout=130)
        counts = json.loads(result.stdout)
        if (set(counts) != {"pending", "verifying", "due", "errors"}
                or any(type(n) is not int or n < 0 for n in counts.values())
                or result.returncode != int(any(counts.values()))):
            raise ValueError
        print(json.dumps(counts, sort_keys=True))
        sys.exit(result.returncode)
except Exception:
    sys.exit("Upload maintenance unavailable")
PY

