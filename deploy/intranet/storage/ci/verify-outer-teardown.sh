#!/bin/sh
# Outer teardown verification for disposable-pitr-harness.sh. Runs as a separate
# workflow step after the harness process has exited, from the Docker daemon's
# own inventory, so it does not trust the harness's teardown report.
#
# Owned resources: containers labelled with the harness tag or the runner's
# run id, any Docker volume that did not exist before the harness started, and
# the harness scratch directory. Pulled images are cache on a disposable runner
# and are deliberately out of scope.
#
# Usage: OUT=<dir> sh verify-outer-teardown.sh   (writes $OUT/outer-teardown.json)
set -eu
OUT="${OUT:?OUT is required}"
RES="$OUT/harness-resources.json"
CHECKS="$OUT/outer-checks.tsv"
: > "$CHECKS"
check() { if eval "$2"; then printf '%s\ttrue\n' "$1" >> "$CHECKS"; else printf '%s\tfalse\n' "$1" >> "$CHECKS"; fi; }
field() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$RES" "$1"; }

if [ -f "$RES" ] && [ -f "$OUT/volumes-before.txt" ]; then
  TAG="$(field harnessTag)"
  RUN_ID="$(field runnerRunId)"
  SCRATCH="$(field scratch)"
  inv_ok=true
  docker ps -a --filter "label=ai.saintvision.run=$TAG" --format '{{.Names}}' > "$OUT/outer-harness-containers.txt" || inv_ok=false
  docker ps -a --filter "label=ai.saintvision.run=$RUN_ID" --format '{{.Names}}' > "$OUT/outer-runner-containers.txt" || inv_ok=false
  docker volume ls -q | LC_ALL=C sort > "$OUT/volumes-after.txt" || inv_ok=false
  LC_ALL=C comm -13 "$OUT/volumes-before.txt" "$OUT/volumes-after.txt" > "$OUT/outer-new-volumes.txt" || inv_ok=false
  check docker-inventory-succeeded '[ "$inv_ok" = true ]'
  check no-harness-containers '[ "$inv_ok" = true ] && [ ! -s "$OUT/outer-harness-containers.txt" ]'
  check no-runner-containers '[ "$inv_ok" = true ] && [ ! -s "$OUT/outer-runner-containers.txt" ]'
  check no-new-volumes '[ "$inv_ok" = true ] && [ ! -s "$OUT/outer-new-volumes.txt" ]'
  check scratch-removed '[ ! -e "$SCRATCH" ]'
  # The harness's own record: every removal it attempted exited 0.
  check harness-teardown-recorded-clean '[ -s "$OUT/teardown.tsv" ] && ! grep -v -E "	(rm-exit-0|not-present|skipped-by-control)$" "$OUT/teardown.tsv" | grep -q .'
else
  check harness-resources-recorded false
fi

python3 - "$CHECKS" "$OUT/outer-teardown.json" <<'PY'
import json, sys
from datetime import datetime, timezone
checks = {}
for line in open(sys.argv[1], encoding="utf-8"):
    name, value = line.rstrip("\n").split("\t")
    checks[name] = value == "true"
doc = {
    "schemaVersion": "card151-disposable-pitr-outer-teardown:1",
    "checks": checks,
    "status": "CLEAN" if checks and all(checks.values()) else "NOT_CLEAN",
    "observedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "scope": "containers labelled with the harness tag or runner run id, volumes created after the harness started, harness scratch; pulled images excluded",
}
open(sys.argv[2], "w", encoding="utf-8").write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
print(json.dumps({"status": doc["status"], "failed": [k for k, v in checks.items() if not v]}))
PY
