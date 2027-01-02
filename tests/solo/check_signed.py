"""Signed temporary issuance; DB answers, private paths and file transfer are synthetic."""
import os,json,sys
from pathlib import Path
from datetime import timedelta
import pytest,psycopg
from tests.test_single_founding_issuance import f,boot,start,initial,issue,seed,exchange,canonical,sha
import founding_prepare as fp
import before91

def test_guard(boot,monkeypatch,tmp_path):
    b=boot
    b.grant.update(database='saintvision',expires=(b.now+timedelta(hours=24)).isoformat())
    seed(b)
    start(b)
    pem=issue(b,initial(b),initial=True)
    records,closing=exchange.local_state(b.trust)
    assert not closing
    for path,raw in b.files.items():
        if b.trust in path.parents:
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_bytes(raw)
    h=tmp_path/'history.json'
    h.write_bytes(canonical({'history':records}))
    cp=tmp_path/'cp.pem';cp.write_bytes(pem)
    for k,v in dict(MOVE_TENANT=b.tenant,TEMP_OPERATION=b.plan['operation'],INSTALL_PIN=sha(canonical(b.grant)),
                    TEMP_PIN=sha(canonical(b.plan)),HISTORY_FILE=h,HISTORY_PIN=sha(h.read_bytes()),
                    CP_FILE=cp,CP_PIN=sha(pem),CP_SECONDS=172800,INSTALL_SECONDS=0,CP_COUNT=1,
                    INV_MIGRATION_DSN='fixture',INV_RECOVERY_EPOCH=b.plan['epoch']).items():
        monkeypatch.setenv(k,str(v))
    monkeypatch.setattr(fp,'TRUST',b.trust)
    monkeypatch.setattr(fp,'secure',lambda p:p)
    monkeypatch.setattr(fp.gate,'secure',lambda p:p)
    monkeypatch.setattr(fp,'snapshot',lambda *args:[('nod_'+'8'*26,)])
    class Db:
        system='123'
        now=b.now+timedelta(hours=2)
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,q,*args):
            if 'version_num' in q:self.rows=[('0074_device_withdrawal',)]
            elif 'to_regclass' in q:self.rows=[(None,)]
            elif 'system_identifier' in q:self.rows=[(self.system,'saintvision',b.plan['epoch'],self.now)]
            elif 'clock_timestamp' in q:self.rows=[(self.now,)]
            elif not q.startswith(('set transaction','select set_config')):raise AssertionError(q)
            return self
        def fetchone(self):return self.rows[0]
        def fetchall(self):return self.rows
    db=Db()
    monkeypatch.setattr(psycopg,'connect',lambda *a,**kw:db)
    before91.main()
    db.system='999'
    with pytest.raises(ValueError):before91.main()
    db.system='123'
    db.now=b.now+timedelta(hours=25)
    with pytest.raises(ValueError):before91.main()
    db.now=b.now+timedelta(hours=2)
    old=h.read_bytes()
    h.write_bytes(canonical({'history':records[:-1]}))
    monkeypatch.setenv('HISTORY_PIN',sha(h.read_bytes()))
    with pytest.raises(ValueError):before91.main()
    h.write_bytes(old);monkeypatch.setenv('HISTORY_PIN',sha(old))
    plan=b.home/'plan.json'
    raw=plan.read_bytes()
    plan.write_bytes(raw[:-1])
    with pytest.raises(ValueError):before91.main()
    plan.unlink()
    with pytest.raises(FileNotFoundError):before91.main()
    plan.write_bytes(raw)
    before91.main()
