( start || exit
SLOT='<node1~node4>' WHEN=S12
test "$(id -u)" = 0; [[ $SLOT =~ ^node[1-4]$ && $WHEN =~ ^S(0|12)$ ]]
/usr/bin/age --version | grep -E '^v?1\.'; sha256sum /usr/bin/age
if [ "$SLOT" = node4 ]; then
  /usr/bin/age-keygen --version | grep -E '^v?1\.'; /usr/bin/pg_restore --version | grep ' 16\.'; sha256sum /usr/bin/age-keygen /usr/bin/pg_restore
elif [ "$SLOT" = node3 ]; then
  /usr/bin/pg_dump --version | grep ' 16\.'; sha256sum /usr/bin/pg_dump
  echo 'PC3에서 NB-240a check를 통과한 뒤 실행합니다.'
env -i PATH=/usr/bin:/bin PGSERVICEFILE=/root/sv-backup-db/service.conf PGPASSFILE=/root/sv-backup-db/pass /opt/saintvision/venv/bin/python -IB - <<'PY'
import os,stat,psycopg,subprocess
from pathlib import Path
def need(ok):
    if not ok: raise SystemExit("중단: 접속 대상, DB 판 또는 권한이 다릅니다")
base=Path('/root/sv-backup-db')
for path,mode in [(base,0o40700),(base/'service.conf',0o100600),(base/'pass',0o100600)]:
    st=path.lstat()
    need(st.st_mode==mode and st.st_uid==0 and (path==base or st.st_nlink==1))
try:
    with psycopg.connect(service="sv_backup",connect_timeout=5) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        need((db.info.host,db.info.port,db.info.dbname,db.info.user,db.info.server_version//10000)==('127.0.0.1',5432,'saintvision','postgres',16))
        need(db.execute("SELECT version_num FROM public.alembic_version").fetchall()==[('0091_single_operator_approval',)])
        need(db.execute("SELECT current_user=session_user AND current_setting('default_transaction_read_only')='on' AND NOT pg_is_in_recovery() AND pg_has_role('sv_runtime','inv_kernel','MEMBER') AND pg_has_role('sv_business','inv_app','MEMBER')").fetchone()==(True,))
        db.execute("SELECT o.operation,o.scope,o.phase,o.digest,f.approval,c.archive FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING(operation,scope) JOIN sv_transition.transition_closures c ON c.operation=o.operation LIMIT 0")
        db.execute("SELECT epoch,singleton FROM inv.control_epoch LIMIT 0")
        db.execute("SELECT node_id,certificate_sha256,tenant_id,recovery_epoch,enabled,certificate_not_after FROM inv.node_channels LIMIT 0")
        snap=db.execute('SELECT pg_export_snapshot()').fetchone()[0]
        subprocess.run(['/usr/bin/pg_dump','--no-password','-Fc','--snapshot='+snap,'--dbname=service=sv_backup'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1800)
except Exception: raise SystemExit("중단: DB 확인 또는 덤프 실패. NB-240a check와 NB-233 결과를 확인하세요") from None
PY
fi
echo "BACKUP_HOST_OK $SLOT S12"
)
