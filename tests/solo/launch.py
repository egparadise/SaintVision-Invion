from pathlib import Path
import os
assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
s=Path('tests/release_journey.sh').read_text()
s=s.replace('private=$(mktemp -d)','private=$(mktemp -d /root/move.XXXXXX)').replace('set -euo pipefail','set -Eeuo pipefail\ntrap \'echo "STOP line $LINENO" >&3\' ERR')
s=s.replace('git worktree add --detach "$private/previous" "$PRIOR"','').replace('cd "$private/previous"','')
s=s[:s.index("record 'initial state")] +s[s.index('export PRIVATE=$private',s.index("record 'initial state")):]
s=s[:s.index('python -m alembic upgrade')] + '''export TRIAL_NODE=$node
python "$DRIVER/driver.py"
if [[ $CASE = rollback ]]; then exit 0; fi
ready
''' +s[s.index("printf '%s\\n%s\\n'"):]
s=s[:s.index('# Check the previous installation')] +s[s.index('cd "$GITHUB_WORKSPACE"'):]
s=s.replace('python -u tests/release_journey.py "$@"','python -u /root/tail.py')
s=s.replace('export SAINTVISION_DEV_CERT_DIR=', '''if [[ $INV_MINIO_IMAGE == docker.io/* ]]; then
  digests=$(docker image inspect --format '{{json .RepoDigests}}' "$INV_MINIO_IMAGE")
  if ! jq -e --arg pin "$INV_MINIO_IMAGE" 'index($pin)!=null' <<< "$digests" >/dev/null; then
    INV_MINIO_IMAGE=${INV_MINIO_IMAGE#docker.io/}
    jq -e --arg pin "$INV_MINIO_IMAGE" 'index($pin)!=null' <<< "$digests" >/dev/null
  fi
fi
export SAINTVISION_DEV_CERT_DIR=''')
Path('/root/launch').write_text(s)
t=Path('tests/release_journey.py').read_text().split('launch(first=True)')[0]
t+="""
launch()
assert httpx.get("http://127.0.0.1:8080/healthz").status_code==200
assert httpx.get("http://127.0.0.1:8080/readyz").status_code==200
for name in ['worker','observer','control-plane']:
 assert subprocess.check_output(['docker','inspect','-f','{{.State.Running}}','saintvision-'+name]).strip()==b'true'
assert subprocess.check_output(['docker','inspect','-f','{{.State.Running}}','former']).strip()==b'false'
import psycopg
with psycopg.connect(owner_dsn) as c:
 assert c.execute('select version_num from public.alembic_version').fetchone()==('0091_single_operator_approval',)
 assert c.execute('select tenant_id::text from inv.tenants').fetchall()==[(tenant_id,)]
 assert c.execute('select epoch::text from inv.control_epoch').fetchall()==[(epoch_id,)]
 assert c.execute('select count(*) from inv.business_runs').fetchone()==(1,)
print('READY_91',round(time.monotonic()-float((tmp_path/'started').read_text()),2),file=os.fdopen(3,'w'),flush=True)
"""
Path('/root/tail.py').write_text(t)
