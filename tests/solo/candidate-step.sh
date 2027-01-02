#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077
# Start in an empty environment. The approved file is held outside the checkout.
here="$(cd -P -- "$(dirname -- "$0")" && pwd)"
readonly here
step="${1:?phase}"; readonly step
case "$step" in ready|upgrade|start|worker|observer|verify) ;; *) exit 2;; esac
if [[ $step = ready || $step = upgrade ]]; then test "${4-}" = FROZEN_74_BACKUP_VERIFIED; fi
card="${2:?private card file}"
readonly card
[[ "$card" = /* && -f "$card" && ! -L "$card" && -O "$card" && $(stat -c %a "$card") = 600 ]]
source "$card" >/dev/null 2>&1
: "${APPROVED_SHA:?}" "${CONTROL_PLANE_ID:?}" "${WORKER_ID:?}" "${OBSERVER_ID:?}" "${MANIFEST_SHA256:?}"
: "${REPO:?}" "${PYTHON_BIN:?}" "${CANDIDATE:?}"
S4_PHASE=$step
readonly S4_PHASE SPACE MOVE_TENANT TEMP_OPERATION INSTALL_PIN TEMP_PIN HISTORY_FILE HISTORY_PIN CP_FILE CP_PIN CP_COUNT CP_SECONDS INSTALL_SECONDS
export TEMP_OPERATION INSTALL_PIN TEMP_PIN HISTORY_FILE HISTORY_PIN CP_FILE CP_PIN CP_COUNT CP_SECONDS INSTALL_SECONDS
readonly FROZEN_DIR FROZEN_PIN
export FROZEN_DIR FROZEN_PIN
export S4_PHASE SPACE RECEIPT MOVE_TENANT
readonly SPACE_RECORD SPACE_PIN OLD_API OLD_API_PIN OLD_FOLDERS_SHA NEW_FOLDERS_SHA MOVE_SYSTEM MOVE_OID
readonly APPROVED_SHA CONTROL_PLANE_ID WORKER_ID OBSERVER_ID MANIFEST_SHA256 REPO PYTHON_BIN CANDIDATE NEW_ENV DIR ORIGIN ISSUER RECEIPT
export APPROVED_SHA CONTROL_PLANE_ID WORKER_ID OBSERVER_ID MANIFEST_SHA256 CANDIDATE DIR ORIGIN ISSUER
cd -P -- "$REPO"
envfile=${NEW_ENV:?}
readonly envfile MIGRATION_FILE AUDIT_FILE
[[ $envfile = /* && -f $envfile && ! -L $envfile && -O $envfile && $(stat -c %a "$envfile") = 600 ]]
set -a
. "$envfile" >/dev/null 2>&1
set +a
set -euo pipefail
set +x
if [[ $step != start || $SPACE = replace ]]; then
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
[[ $SPACE = keep || $SPACE = later || $SPACE = replace ]]
if [[ $SPACE = replace ]]; then
  systemctl is-active --quiet ssh.service || { echo 'STOP ssh.service' >&2; exit 3; }
  readonly OLD_RUNS_PIN SCREEN_KEY_PIN LISTEN_PIN
  export OLD_RUNS_PIN SCREEN_KEY_PIN LISTEN_PIN
  export SPACE_RECORD SPACE_PIN OLD_API OLD_API_PIN OLD_FOLDERS_SHA NEW_FOLDERS_SHA MOVE_SYSTEM MOVE_OID
  echo 'b0b0813420a040d319ace2d0eae93eb5e96eaf2a5fb3e89a050a0b1722116e56  '"$here/replace_guard.py" | sha256sum -c --status
  "$PYTHON_BIN" -IB "$here/replace_guard.py" guard
fi
test "$CANDIDATE" = /root/c19-inputs/candidate/candidate.json
if [[ $step = ready || $step = upgrade ]]; then
  "$PYTHON_BIN" -IB "$here/candidate-check.py" pins
else
  "$PYTHON_BIN" -IB "$here/candidate-check.py" ready
fi
if [[ $step = verify ]]; then
  inspect candidate-five "$CANDIDATE"
  test "$(docker inspect --format '{{.State.Health.Status}}' saintvision-observer)" = healthy
  echo CANDIDATE_VERIFIED
  exit 0
fi
if [[ $step = start || $step = worker || $step = observer ]]; then
export INV_RELEASE_BACKUP_RECEIPT="${RECEIPT:?}"
python tools/recover_pc3_data.py --approve up
bash deploy/release/pc3-services.sh config
preview="$(bash deploy/release/pc3-services.sh preflight 2>&1)"
test "$(grep '^Data recreation ' <<<"$preview")" = "Data recreation not required."
  bash deploy/release/pc3-services.sh ps
  if [[ $SPACE = replace ]]; then
    case "$step" in
      start) test "${3-}" = WRITERS_STOPPED_OK; service=control-plane;;
      worker) test "${3-}" = KILL_202_AND_DB_VERIFIED; service=worker;;
      observer) test "${3-}" = FOUR_CANCELLED_AND_ZERO_PENDING; service=observer;;
    esac
    "$PYTHON_BIN" -IB "$here/replace_guard.py" guard
    docker compose --project-name "$INV_RELEASE_COMPOSE_PROJECT" -f "$REPO/docker-compose.prod.yml" up -d --no-build --pull=never --no-deps --no-recreate "$service"
    if [[ $step = start ]]; then
      for i in {1..90}; do
        if [[ $(docker inspect -f '{{.State.Health.Status}}' saintvision-control-plane) = healthy ]]; then break; fi
        sleep 1
      done
      env S4_PHASE=api "$PYTHON_BIN" -IB "$here/replace_guard.py" guard
      echo API_ONLY_CONFIRMED
      docker inspect -f 'API_CONTAINER {{.Id}}' saintvision-control-plane
    elif [[ $step = worker ]]; then
      test "$(docker inspect -f '{{.State.Running}}' saintvision-worker)" = true
      echo WORKER_CONFIRMED
    else
      test "$(docker inspect -f '{{.State.Running}}' saintvision-observer)" = true
      echo OBSERVER_CONFIRMED
    fi
    exit 0
  fi
  test "$step" = start
  test "${3-}" = WRITERS_STOPPED_OK
  bash deploy/release/pc3-services.sh up
  for name in postgres minio control-plane worker observer; do
    test "$(docker inspect --format '{{.State.Running}}' "saintvision-$name")" = true
  done
  echo CANDIDATE_UP_CONFIRMED
  exit 0
fi
test "${4-}" = FROZEN_74_BACKUP_VERIFIED
python tools/check_migration_roles.py
proof=$(python -I -B - <<'PY'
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
            dsn=os.environ["INV_"+role+"_DSN"]
            if role=="MIGRATION": dsn=dsn.replace("postgresql+psycopg:","postgresql:",1)
            c=held.enter_context(psycopg.connect(dsn,connect_timeout=5,application_name=secrets.token_hex(16)))
            c.read_only=True
            return c
        c=local("MIGRATION")
        c.execute('set transaction isolation level repeatable read read only')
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
        if c.execute("select tenant_id::text from inv.tenants").fetchall()!=[(os.environ["MOVE_TENANT"],)] or c.execute("select tenant_id::text from public.tenants").fetchall()!=[(os.environ["MOVE_TENANT"],)]: raise SystemExit("STOP organization")
        if c.execute("select version_num from public.alembic_version").fetchall()!=[("0074_device_withdrawal",)] or c.execute("select epoch::text from inv.control_epoch where singleton").fetchall()!=[(os.environ["INV_RECOVERY_EPOCH"],)] or c.execute("select to_regnamespace('sv_transition') is null").fetchone()!=(True,): raise SystemExit("STOP source")
        import hashlib,sys
        from pathlib import Path
        sys.path.insert(0,str(Path.cwd()/'tools'))
        import pc3_restore as pc
        def need(x):
            if not x:raise SystemExit('STOP frozen mismatch')
        folder=Path(os.environ['FROZEN_DIR'])
        need(folder.is_absolute() and folder.resolve()==folder)
        with pc.opened(folder/'manifest.json') as stream:
            need(pc.digest(stream)==os.environ['FROZEN_PIN'])
            stream.seek(0)
            m=json.load(stream)
        with pc.opened(folder/'snapshot.dump') as stream:
            need(pc.digest(stream)==m['archiveSha256'] and os.fstat(stream.fileno()).st_size==m['archiveBytes'])
        row,=c.execute("""select oid,extract(epoch from pg_postmaster_start_time())::text,
            extract(epoch from stats_reset)::text,(pg_control_checkpoint()).timeline_id,
            current_setting('data_directory') from pg_database cross join pg_stat_wal
            where datname=current_database() and not pg_is_in_recovery()""").fetchall()
        need(row[0]==m['sourceOid'] and row[2] and row[4]=='/var/lib/postgresql/data')
        need(m['revision']=='0074_device_withdrawal' and m['operational']==pc.operational_settings(c))
        need(pc.inventory(c)==m['inventory'] and pc.content_digest(c,m['inventory'])==m['contentSha256'])
        obj,=json.loads(read('inspect',container))
        mount,=[x for x in obj['Mounts'] if x['Destination']==row[4]]
        need(mount['Type']=='volume' and mount['Name']==os.environ['INV_POSTGRES_VOLUME'] and mount['RW'])
        vol,=json.loads(read('volume','inspect',mount['Name']))
        need(vol['Mountpoint']==mount['Source'] and vol['Driver']=='local')
        proof=[row,expected,obj['Id'],obj['Image'],obj['State']['StartedAt'],mount,vol['CreatedAt'],
               read('exec',obj['Id'],'stat','-c','%d:%i',row[4]),
               {k:os.environ[k] for k in ('FROZEN_PIN','INSTALL_PIN','TEMP_PIN','HISTORY_PIN','CP_PIN','CP_COUNT','MANIFEST_SHA256','INV_RECOVERY_EPOCH')}]
        if os.environ['SPACE']=='replace':
            proof.append([os.environ[k] for k in ('SPACE_PIN','OLD_FOLDERS_SHA','NEW_FOLDERS_SHA','OLD_API_PIN','OLD_RUNS_PIN','LISTEN_PIN','SCREEN_KEY_PIN')])
        print(hashlib.sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest())
try: prove()
except Exception as e: raise SystemExit("STOP target "+type(e).__name__) from None
PY
)
[[ $proof =~ ^[0-9a-f]{64}$ ]]
if [[ $step = upgrade && ${5-} != "$proof" ]]; then echo "STOP frozen identity" >&2; exit 1; fi
"$PYTHON_BIN" -IB "$here/before91.py"
echo PRE_MIGRATION_LIST_CONFIRMED "$proof"
if [[ $step = upgrade ]]; then
  test "${3-}" = APPROVE_0074_TO_0091
  INV_MIGRATION_CHECK_ROLES=1 python -m alembic upgrade 0091_single_operator_approval
  python tools/check_transition_definer_profile.py --expect base --json
  echo BASE_PROFILE_OK
fi
