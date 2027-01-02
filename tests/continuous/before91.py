"""Read-only S3 prerequisite verification, immediately before the candidate upgrade."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import base64, hashlib, json, os, sys

def require(ok):
    if not ok:
        raise ValueError('S3 incomplete')

def approved(path, expected, read):
    raw = read(path)
    require(hashlib.sha256(raw).hexdigest() == expected)
    return raw

def scope_check(grant, scope):
    require(all(grant[k] == scope[k] for k in ('systemIdentifier','database','tenant','epoch')))

def lifetime(now, expires, ends, selected, minimum, install_minimum, count):
    require(type(minimum) is int and minimum >= 172800 and type(install_minimum) is int and install_minimum >= 0)
    require(1 <= count <= 3 and len(ends) == count and selected == max(ends))
    require(selected - now >= timedelta(seconds=minimum))
    if install_minimum:
        require(expires - now >= timedelta(seconds=install_minimum))

def main():
    sys.path.insert(0, str(Path.cwd()/'tools'))
    import founding_prepare as fp
    import psycopg
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    env = os.environ
    tenant = env['MOVE_TENANT']
    op = env['TEMP_OPERATION']
    fp.uuid_text(op)
    with psycopg.connect(env['INV_MIGRATION_DSN'].replace('postgresql+psycopg:', 'postgresql:', 1)) as c:
        c.execute('set transaction isolation level repeatable read read only')
        c.execute("select set_config('inv.tenant_id',%s,true)", (tenant,))
        require(c.execute('select version_num from public.alembic_version').fetchall()==[('0074_device_withdrawal',)])
        require(c.execute("select to_regclass('inv.bootstrap_closures')").fetchone()==(None,))
        ((system,db,epoch,now),)=c.execute('select system_identifier::text,current_database(),epoch::text,clock_timestamp() from pg_control_system(), inv.control_epoch where singleton').fetchall()
        scope=dict(tenant=tenant,systemIdentifier=system,database=db,epoch=epoch)
        require(epoch==env['INV_RECOVERY_EPOCH'] and db=='saintvision')
        home,grant,_=fp.bootstrap.installation(fp.TRUST,tenant)
        require(approved(home/'installation.json',env['INSTALL_PIN'],fp.read)==fp.canonical(grant))
        scope_check(grant,scope)
        path=fp.gate.directory(fp.TRUST,op)
        raw=approved(path/'plan.json',env['TEMP_PIN'],fp.read)
        plan=fp.parse(raw)
        history=fp.parse(approved(Path(env['HISTORY_FILE']),env['HISTORY_PIN'],fp.read))['history']
        certs,leaves=fp.exchange.replay(fp.TRUST,grant,history)
        require(set(certs)=={'issuer','root','CP'} and leaves)
        pem=approved(Path(env['CP_FILE']),env['CP_PIN'],fp.read)
        cp,issuer=x509.load_pem_x509_certificates(pem)
        require(issuer==certs['issuer'] and pem==cp.public_bytes(Encoding.PEM)+issuer.public_bytes(Encoding.PEM))
        selected=cp.public_bytes(Encoding.DER)
        ends=[]; matches=[]
        for index,item in enumerate(history):
            if item['request']['slot']!='CP' or item['result']=='spent':
                continue
            der=base64.b64decode(item['result'],validate=True)
            leaf=x509.load_der_x509_certificate(der)
            ends.append(leaf.not_valid_after_utc)
            if der==selected:
                matches.append(index)
        index,=matches
        req=history[index]['request']
        prior,used=fp.exchange.replay(fp.TRUST,grant,history[:index])
        issued=cp.not_valid_after_utc-fp.gate.LIFETIME+fp.gate.BACKDATE
        require(cp.not_valid_before_utc<=issued<=now and issued<fp.utc(req['expires'])<=fp.utc(grant['expires']))
        require(fp.utc(req['expires'])==min(fp.utc(grant['expires']),fp.utc(plan['expires'])))
        fp.gate.verified_roles(raw,fp.read(path/'plan-signatures.json'),fp.TRUST,issued,initial_01b=True)
        require(plan['operation']==req['operation']==op and plan['tenant']==tenant and plan['epoch']==epoch)
        require(plan['approvalMode']==fp.SINGLE and plan['approvalModeVersion']==0 and plan['renewal'] is None)
        require(plan['use01b']['leaves']==used and plan['control']['spki']==grant['targets']['CP']['spki'])
        chain=b''.join(certs[k].public_bytes(Encoding.PEM) for k in ('issuer','root'))
        require(fp.digest(chain)==plan['caDigest'])
        require(sorted(r[0] for r in fp.snapshot(c,tenant))==sorted(fp.parse(fp.read(path/'legacy.json'))['oldNodeIds']))
        lifetime(c.execute('select clock_timestamp()').fetchone()[0],fp.utc(grant['expires']),ends,
                 cp.not_valid_after_utc,int(env['CP_SECONDS']),int(env['INSTALL_SECONDS']),int(env['CP_COUNT']))
    print('S3_BEFORE_91_OK')
if __name__=='__main__':
    try:main()
    except Exception as exc:
        raise SystemExit('S3_BEFORE_91_STOP '+type(exc).__name__) from None
