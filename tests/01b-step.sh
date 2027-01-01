#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077
# Start in an empty environment. The approved file is held outside the checkout.
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
readonly here
step="${1:?phase}"; readonly step
case "$step" in pins|ready|upgrade|start|verify) ;; *) exit 2;; esac
card="${2:?private card file}"
readonly card
[[ "$card" = /* && -f "$card" && ! -L "$card" && -O "$card" && $(stat -c %a "$card") = 600 ]]
source "$card" >/dev/null 2>&1
: "${APPROVED_SHA:?}" "${CONTROL_PLANE_ID:?}" "${WORKER_ID:?}" "${OBSERVER_ID:?}" "${MANIFEST_SHA256:?}"
: "${REPO:?}" "${PYTHON_BIN:?}" "${CANDIDATE:?}" "${OLD_ENV:?}" "${LEGACY:?}"
S4_PHASE=$step
readonly S4_PHASE SPACE
export S4_PHASE SPACE RECEIPT OLD_ENV
readonly APPROVED_SHA CONTROL_PLANE_ID WORKER_ID OBSERVER_ID MANIFEST_SHA256 REPO PYTHON_BIN CANDIDATE OLD_ENV LEGACY NEW_ENV DIR ORIGIN ISSUER RECEIPT
export APPROVED_SHA CONTROL_PLANE_ID WORKER_ID OBSERVER_ID MANIFEST_SHA256 CANDIDATE DIR ORIGIN ISSUER
cd -P -- "$REPO"
if [[ $step = pins ]]; then envfile=$OLD_ENV; else envfile=${NEW_ENV:?}; fi
readonly envfile MIGRATION_FILE AUDIT_FILE
[[ $envfile = /* && -f $envfile && ! -L $envfile && -O $envfile && $(stat -c %a "$envfile") = 600 ]]
set -a
. "$envfile" >/dev/null 2>&1
set +a
set -euo pipefail
set +x
if [[ $step != start ]]; then
  for f in "${MIGRATION_FILE:?}" "${AUDIT_FILE:?}"; do
    [[ $f = /* && -f $f && -O $f && ! -L $f && $(stat -c %a "$f") = 600 ]]
  done
  INV_MIGRATION_DSN="$(<"$MIGRATION_FILE")"
  INV_AUDIT_DSN="$(<"$AUDIT_FILE")"
  export INV_MIGRATION_DSN INV_AUDIT_DSN
fi
export PATH="${PYTHON_BIN%/*}:$PATH"
test "$(command -v python)" = "$PYTHON_BIN"
export INV_UPLOAD_TLS=0 INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="$APPROVED_SHA" INV_RELEASE_APPROVED_SHA="$APPROVED_SHA"
unset INV_RELEASE_ROLLBACK_MANIFEST INV_RELEASE_LEGACY_FOUR INV_RECREATE_DATA INV_WORKSPACE_BACKUP_DIR PYTHONPATH
export PYTHONDONTWRITEBYTECODE=1
test "${INV_BUILDKIT_PRODUCT_ENABLED:-0}" = 0
test "${INV_BUILDKIT_REFERENCE_ENABLED:-0}" = 0
inspect() (
  export INV_RELEASE_INSPECTION_DSN="${INV_MIGRATION_DSN/#postgresql+psycopg:/postgresql:}"
  test -n "$INV_RELEASE_INSPECTION_DSN"
  python tools/role_release_manifest.py inspect --expect "$1" --manifest "$2"
)
if [[ $step = pins ]]; then
  "$PYTHON_BIN" -IB "$here/01b-check.py" pins
  inspect legacy-four "$LEGACY"
  exit 0
fi
"$PYTHON_BIN" -IB "$here/01b-check.py" ready
if [[ $step = verify ]]; then
  inspect candidate-five "$CANDIDATE"
  test "$(docker inspect --format '{{.State.Health.Status}}' saintvision-observer)" = healthy
  echo CANDIDATE_VERIFIED
  exit 0
fi
export INV_RELEASE_BACKUP_RECEIPT="${RECEIPT:?}"
python tools/recover_pc3_data.py --approve up
bash deploy/release/pc3-services.sh config
preview="$(bash deploy/release/pc3-services.sh preflight 2>&1)"
test "$(grep '^Data recreation ' <<<"$preview")" = "Data recreation required. Review backup and outage before INV_RECREATE_DATA='postgres'."
if [[ $step = start ]]; then
  test "${3-}" = WRITERS_STOPPED_OK
  bash deploy/release/pc3-services.sh ps
  INV_RECREATE_DATA=postgres bash deploy/release/pc3-services.sh up
  for name in postgres minio control-plane worker observer; do
    test "$(docker inspect --format '{{.State.Running}}' "saintvision-$name")" = true
  done
  echo CANDIDATE_UP_CONFIRMED
  exit 0
fi
python tools/check_migration_roles.py
python -I -B - <<'PY'
import json, os, secrets, select, subprocess as sp, psycopg
from contextlib import ExitStack
def prove():
    container="saintvision-postgres"
    def read(*cmd):
        return sp.check_output(["docker",*cmd],text=True,stderr=sp.DEVNULL,timeout=10).strip()
    network,=json.loads(read("inspect","-f","{{json .NetworkSettings.Networks}}",container))
    identity="select system_identifier::text, current_database() from pg_catalog.pg_control_system()"
    expected=json.loads(read("exec",container,"sh","-ec",
        'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
        "sh","select row_to_json(t) from ("+identity+") t"))
    with ExitStack() as held:
        def local(role):
            dsn=os.environ["INV_"+role+"_DSN"].replace("postgresql+psycopg:","postgresql:",1)
            c=held.enter_context(psycopg.connect(dsn,connect_timeout=5,application_name=secrets.token_hex(16)))
            c.read_only=True
            return c
        c=local("MIGRATION")
        if c.execute(identity).fetchone()!=(expected["system_identifier"],expected["current_database"]):
            raise SystemExit("STOP target migration")
        def match(row):
            pid,name,db=row
            c.execute("select pg_catalog.pg_stat_clear_snapshot()")
            if db!=c.info.dbname or c.execute("select datname from pg_catalog.pg_stat_activity where pid=%s and application_name=%s",(pid,name)).fetchall()!=[(db,)]:
                raise SystemExit("STOP target session")
        audit=local("AUDIT")
        match(audit.execute("select pg_backend_pid(),current_setting('application_name'),current_database()").fetchone())
        script="""
import sys,json,secrets,psycopg
held=[]
for dsn in json.loads(sys.stdin.readline()):
    x=psycopg.connect(dsn.replace('postgresql+psycopg:','postgresql:',1),application_name=secrets.token_hex(16),connect_timeout=5)
    x.read_only=True
    held.append(x)
    print(json.dumps(x.execute("select pg_backend_pid(),current_setting('application_name'),current_database()").fetchone()),flush=True)
    if not sys.stdin.readline(): sys.exit(1)
"""
        with sp.Popen(["docker","run","--pull=never","--rm","-i","--network",network,"--entrypoint","python",os.environ["CONTROL_PLANE_ID"],"-IBc",script],
                      stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.DEVNULL,text=True) as p:
            try:
                print(json.dumps([os.environ["INV_"+n+"_DSN"] for n in ("RUNTIME","BUSINESS")]),file=p.stdin,flush=True)
                for _ in range(2):
                    if not select.select([p.stdout],[],[],15)[0]: raise TimeoutError()
                    match(json.loads(p.stdout.readline()))
                    print("ok",file=p.stdin,flush=True)
                if p.wait(timeout=10): raise RuntimeError()
            finally:
                if p.poll() is None:
                    p.stdin.close()
                    try: p.wait(timeout=8)
                    except sp.TimeoutExpired: p.kill()
        if os.environ["SPACE"]=="later":
            c.execute("set local row_security=off")
            for table in ("public.workspaces","public.workspace_volumes","public.artifacts","public.data_locations",
                          "inv.storage_objects","inv.checkpoints","inv.checkpoint_objects","inv.workspace_restores",
                          "inv.output_ingestions","inv.workspace_checkouts","inv.workspace_resumptions","inv.workspace_edits","inv.workspace_starts"):
                if c.execute("select exists(select from "+table+")").fetchone()!=(False,):
                    raise SystemExit("STOP existing storage records")
        if c.execute("select version_num from public.alembic_version").fetchall()!=[("0074_device_withdrawal",)] or c.execute("select epoch::text from inv.control_epoch where singleton").fetchall()!=[(os.environ["INV_RECOVERY_EPOCH"],)] or c.execute("select to_regnamespace('sv_transition') is null").fetchone()!=(True,): raise SystemExit("STOP source")
try: prove()
except Exception as e: raise SystemExit("STOP target "+type(e).__name__) from None
PY
echo PRE_MIGRATION_LIST_CONFIRMED
if [[ $step = upgrade ]]; then
  test "${3-}" = APPROVE_0074_TO_0091
  INV_MIGRATION_CHECK_ROLES=1 python -m alembic upgrade 0091_single_operator_approval
  python tools/check_transition_definer_profile.py --expect base --json
  echo BASE_PROFILE_OK
fi
