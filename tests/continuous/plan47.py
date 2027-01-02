"""PC3, S9. Run with isolated CPython and the reviewed product checkout."""
import argparse
import ctypes
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from datetime import timedelta, timezone
from hashlib import sha256
from uuid import UUID

BASE = Path('/etc/saintvision')
STORE = BASE / 'founding-plans'
OUT = BASE / 'handover/plan-full'
FILES = {'legacy.json', 'use01b.json', 'plan.json'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(raw):
    return sha256(raw).hexdigest()


def revise(gate, raw, now):
    p = gate.document(raw, gate.FIELDS)
    require(p['purpose'] == gate.PURPOSE and p['approvalMode'] == 'single-operator'
            and type(p['approvalModeVersion']) is int and p['approvalModeVersion'] > 0
            and gate.canonical(p) == raw, 'full single plan required')
    start = gate.utc(p['expires']) - timedelta(hours=4)
    require(start <= now < gate.utc(p['expires']), 'invalid plan time')
    times = gate.renewal_times(p, now)
    old = start + timedelta(hours=71)
    new = start + timedelta(hours=47)
    require(set(times) == {'CP', *gate.SLOTS} and len(times) == 6 and set(times.values()) == {old}
            and p['renewal']['overlapSeconds'] == 14400, 'unexpected original schedule')
    p['renewal']['controlExpiry'] = new.isoformat()
    for slot in gate.SLOTS:
        p['renewal']['nodeExpiries'][slot] = new.isoformat()
    result = gate.canonical(p)
    check = gate.document(result, gate.FIELDS)
    require(gate.renewal_times(check, now) == dict.fromkeys(times, new), 'invalid result')
    check['renewal']['controlExpiry'] = old.isoformat()
    for slot in gate.SLOTS:
        check['renewal']['nodeExpiries'][slot] = old.isoformat()
    require(gate.canonical(check) == raw, 'other fields changed')
    return result, start


def private(fp, path, directory=True):
    require(path.is_absolute() and '..' not in path.parts, 'absolute protected path required')
    info = fp.secure(path).lstat()
    require(info.st_mode == (stat.S_IFDIR | 0o700 if directory else stat.S_IFREG | 0o600)
            and (directory or info.st_nlink == 1), 'unsafe permissions')
    return path


def bundle(fp, path):
    require({f.name for f in private(fp, path).iterdir()} == FILES, 'unexpected file set')
    return {n: fp.read(private(fp, path / n, False)) for n in FILES}


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(src, target):
    sync_dir(src)
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(src), -100, os.fsencode(target), 1):
        raise OSError(ctypes.get_errno(), 'exclusive publication failed')
    sync_dir(src.parent)
    sync_dir(target.parent)
    require(not os.path.lexists(src), 'staging still present')


def expected(fp, auth, original, now, operation):
    raw = original['plan.json']
    revised, start = revise(fp.gate, raw, now)
    for data in (raw, revised):
        doc = fp.gate.document(data, fp.gate.FIELDS)
        auth.identity(doc, data, 'leaf-issuance')
        require(doc['operation'] == operation and str(UUID(operation)) == operation, 'wrong operation')
        for name in ('legacy.json', 'use01b.json'):
            aux = fp.parse(original[name])
            require(fp.canonical(aux) == original[name] and all(aux[k] == doc[k] for k in
                    ('tenant', 'epoch', 'operation')), 'scope changed')
        require(doc['use01b']['recordDigest'] == digest(original['use01b.json']), 'usage changed')
    return dict(original, **{'plan.json': revised}), start


def clock(fp, dsn, doc):
    import psycopg
    with psycopg.connect(fp.read(private(fp, dsn, False)).decode().strip()) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (doc['tenant'],))
        ((epoch, stamp),) = conn.execute(
            'SELECT epoch::text,clock_timestamp() FROM inv.control_epoch WHERE singleton').fetchall()
        require(epoch == doc['epoch'], 'epoch changed')
        return stamp.astimezone(timezone.utc)


def verify(fp, auth, args, op):
    require(str(UUID(op)) == op, 'invalid operation')
    home = private(fp, STORE / op)
    require({x.name for x in home.iterdir()} == {'original', 'receipt.json'}, 'not fresh')
    original = bundle(fp, home / 'original')
    now = clock(fp, args.dsn_file, fp.parse(original['plan.json']))
    result, start = expected(fp, auth, original, now, op)
    require(bundle(fp, OUT) == result and fp.read(private(fp, home / 'receipt.json', False)) ==
            receipt(fp, original, result), 'published plan differs')
    require(now + timedelta(minutes=10) < start + timedelta(hours=4), 'approval time insufficient')
    return result, start, original


def receipt(fp, original, result):
    return fp.canonical({k: {n: digest(files[n]) for n in FILES}
                         for k, files in [('original', original), ('published', result)]})


def product(args, name, *argv):
    cmd = [sys.executable, '-E', '-s', '-B', str(args.repo / 'tools' / name), *argv]
    return subprocess.run(cmd, cwd=args.repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, check=True).stdout


def make(fp, auth, args):
    require(not os.path.lexists(OUT), 'plan-full exists')
    if not os.path.lexists(STORE):
        fp.folder(STORE)
    private(fp, STORE)
    tmp = Path(tempfile.mkdtemp(dir=STORE, prefix='.new-'))
    original = tmp / 'original'
    extra = ['--previous', args.previous] if args.previous else []
    product(args, 'founding_prepare.py', 'plan', '--public', args.public, '--evidence', args.evidence,
            '--dsn-file', args.dsn_file, '--requester', args.requester, '--out', original, *extra)
    before = bundle(fp, original)
    doc = fp.parse(before['plan.json'])
    op = doc['operation']
    result, _ = expected(fp, auth, before, clock(fp, args.dsn_file, doc), op)
    require(doc['requester'] == args.requester, 'requester changed')
    ready = Path(tempfile.mkdtemp(dir=STORE, prefix='.new-'))
    for name, data in result.items():
        fp.append(ready / name, data)
    require(bundle(fp, ready) == result and bundle(fp, original) == before, 'readback failed')
    fp.append(tmp / 'receipt.json', receipt(fp, before, result))
    sync_dir(original)
    publish(tmp, STORE / op)
    publish(ready, OUT)
    return op


def main():
    import fcntl
    require(sys.platform == 'linux' and os.geteuid() == 0 and sys.flags.isolated, 'isolated Linux root only')
    os.umask(0o077)
    parser = argparse.ArgumentParser(allow_abbrev=False)
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('make', 'register'):
        cmd = sub.add_parser(name, allow_abbrev=False)
        cmd.add_argument('--repo', type=Path, required=True)
        cmd.add_argument('--dsn-file', type=Path, required=True)
        if name == 'make':
            cmd.add_argument('--public', type=Path, required=True)
            cmd.add_argument('--evidence', type=Path, required=True)
            cmd.add_argument('--requester', required=True)
            cmd.add_argument('--previous', type=Path)
        else:
            cmd.add_argument('--operation', required=True)
            cmd.add_argument('--confirm', required=True)
    args = parser.parse_args()
    for path in vars(args).values():
        if isinstance(path, Path):
            require(path.is_absolute() and '..' not in path.parts, 'absolute paths only')
    for path in (args.repo / 'tools', args.repo / 'services/control-plane/src',
                 args.repo / 'contracts/proposed/fleet5-node-ca-founding'):
        for parent in (path, *path.parents):
            info = parent.lstat()
            require(info.st_uid == 0 and stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022,
                    'unprotected checkout')
    sys.path.insert(0, str(args.repo / 'tools'))
    import founding_prepare as fp
    import node_authority as auth
    private(fp, args.dsn_file, False)
    private(fp, OUT.parent)
    fd = os.open(fp.secure(BASE), os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    op = make(fp, auth, args) if args.action == 'make' else args.operation
    result, start, original = verify(fp, auth, args, op)
    checksum = digest(result['plan.json'])
    print('OPERATION', op)
    print('ORIGINAL_SHA256', digest(original['plan.json']))
    print('PLAN_SHA256', checksum)
    print('T UTC', start.isoformat(), 'PLAN_EXPIRES', (start + timedelta(hours=4)).isoformat())
    for slot in ['CP', *sorted(fp.gate.SLOTS)]:
        print(slot, (start + timedelta(hours=71)).isoformat(), '->', (start + timedelta(hours=47)).isoformat())
    print('IMPORT_STRICTLY_BEFORE', (start + timedelta(hours=43)).isoformat())
    if args.action == 'register':
        require(args.confirm == checksum, 'reviewed digest required')
        fp.append(STORE / op / 'register.started', checksum.encode())
        answer = product(args, 'node_authority.py', 'register', '--document', OUT / 'plan.json',
                         '--dsn-file', args.dsn_file, '--confirm', checksum)
        print(answer.decode().strip())
        print('승인 화면의 contentDigest와 원문 여섯 만료를 위 값과 대조하세요.')
        print('PLAN47_REGISTERED')
    else:
        print('PLAN47_READY')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('PLAN47_STOP', type(exc).__name__, '파일을 지우거나 옮기지 말고 담당자에게 알리세요.', file=sys.stderr)
        sys.exit(1)
