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
pos=s.index("docker exec saintvision-postgres pg_dump")
s=s[:pos]+'python "$DRIVER/real_s3.py"\n'+s[pos:]
Path('/root/launch').write_text(s)
t=Path('tests/release_journey.py').read_text().split('launch(first=True)')[0]
t=t.split("command('python','tools/prepare_server_config.py'")[0]
t+="""
def report(t,e,tb):
 print('FIELD_FAIL',t.__name__,[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(tb)[-5:]],file=os.fdopen(3,'w',closefd=False),flush=True)
sys.excepthook=report
s3=tmp_path/'s3'
api=json.loads(api_config_path.read_bytes())
api['identity'].update(audience='sv-api',client_ids=['sv-portal'])
api['approvalLogin']=dict(portalOrigin=origin,receiptKeyFile=a+'product.pem')
api_config_path.write_text(json.dumps(api))
(bundle/'product.pem').write_bytes(Ed25519PrivateKey.generate().private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
jwks=json.loads((bundle/'jwks.json').read_bytes())
jwks['expiresAt']=int(time.time())+14400
(bundle/'jwks.json').write_text(json.dumps(jwks))
for dest,src in [('ca.pem','public/chain.pem'),('client.pem','CP.pem'),('client.key','CP/control-key.pem')]:
 shutil.copyfile(s3/src,bundle/dest)
command('python','tools/prepare_server_config.py','--image',os.environ['BACKEND'],'--directory',str(bundle),'--worker-volume',os.environ['INV_WORKER_CONFIG_VOLUME'],'--volume',os.environ['INV_CONFIG_VOLUME'],'--observer-dsn-file',str(dsn))
exec(compile((Path(os.environ['DRIVER'])/'s4.py').read_text(),'s4.py','exec'))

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
