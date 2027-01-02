& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$repo = '<후보 저장소 폴더의 절대 경로>'
$planSha = '<PC3 화면의 PLAN47_REGISTERED 줄에 나온 본 계획의 SHA-256 64자>'
$from = '내려받기'  # 다른 폴더에 저장했을 때만 그 폴더의 절대 경로로 바꿉니다
if (($python + $repo + $planSha + $from) -match '[<>]') { throw '중단: 채우지 않은 값이 있습니다' }
if ($planSha -cnotmatch '^[0-9a-f]{64}$') { throw '중단: 해시는 소문자 16진수 64자입니다' }
if ($from -ceq '내려받기') { $from = (New-Object -ComObject Shell.Application).NameSpace('shell:Downloads').Self.Path }
if (-not (Test-Path -LiteralPath $from -PathType Container)) { throw "중단: 내려받은 폴더가 없습니다: $from" }
$code = @'
import os, re, secrets, stat, sys
from datetime import datetime, timezone
from pathlib import Path
repo, source, pin = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path[:0] = [str(repo / 'tools'), str(repo / 'contracts/proposed/fleet5-node-ca-founding')]
import issuance_gate as gate
from node_bootstrap_issuance import read
from node_bootstrap_windows import TRUST, secure
from node_issuance_authority import PLAN, _product, parse, public_key, verify_issuance
from node_transition_approval import digest
HOME = TRUST / 'handover' / 'plan-full'
def need(ok, why):
    if not ok: raise SystemExit('STOP ' + why)
def minutes(raw):
    # The same checks the transfer signature makes. Returns the whole minutes that are left.
    if len(raw) > 65536: raise ValueError('larger than the product reads')
    try:
        proof = parse(raw)
        if set(proof) != {'receipt', 'productSignature'}: raise ValueError('not a product proof')
        if proof['receipt']['planSha256'] != pin: raise ValueError('belongs to another plan')
        try: _product(plan, paper, proof, TRUST)
        except Exception: raise ValueError('receipt or product signature does not fit this plan')
        used, until, now = gate.utc(proof['receipt']['usedAt']), gate.utc(proof['receipt']['expires']), datetime.now(timezone.utc)
        if now < used: raise ValueError('used later than the clock of this PC')
        if now >= until: raise ValueError('expired')
    except (KeyError, TypeError, AttributeError, UnicodeError): raise ValueError('not a product proof') from None
    return int((until - now).total_seconds() // 60)
def place(path, data):
    part = path.parent.parent / ('.proof.json.' + secrets.token_hex(6) + '.part')  # a new name every time, beside plan-full
    with open(part, 'xb') as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    try: fine = secure(part).read_bytes() == data
    except ValueError: fine = False
    if not fine:
        part.unlink()
        raise SystemExit('STOP this window cannot make a private file there. use the normal window of the owner, not the administrator one')
    try: os.rename(part, path)  # never replaces a file on Windows
    except FileExistsError: raise SystemExit('STOP another proof.json appeared. do not delete it') from None
def main():
    global plan, paper
    need(secure(HOME).is_dir(), 'handover plan-full is not a folder')
    paper = read(HOME / 'plan.json')
    need(digest(paper) == pin, 'plan.json differs from the PC3 screen')
    plan = gate.document(paper, gate.FIELDS)  # canonical bytes and exactly these fields
    need(plan['purpose'] == PLAN and plan['approvalMode'] == 'single-operator' and type(plan['approvalModeVersion']) is int and plan['approvalModeVersion'] > 0 and plan['renewal'] is not None, 'plan.json is not the full single-operator plan')
    need(datetime.now(timezone.utc) < gate.utc(plan['expires']), 'the plan has expired')
    for left in HOME.parent.glob('.proof.json.*.part'): print('LEFT_BY_A_CUT', left.name, 'not deleted')
    public_key(TRUST / 'issuance', 'product.pub', 'product.spki-sha256')
    signed = HOME / 'plan-signatures.json'
    done = os.path.lexists(signed)
    if done:
        try: verify_issuance(plan, paper, read(signed), TRUST)
        except Exception: raise SystemExit('STOP plan-signatures.json is already there but does not fit this plan. do not delete it and do not sign') from None
    final, good = HOME / 'proof.json', {}
    there = None
    if os.path.lexists(final):
        there = read(final)
        try: left = minutes(there)
        except ValueError as error: raise SystemExit('STOP proof.json is already there but ' + str(error) + '. do not delete it')
        good[there] = left
    for name in sorted(os.listdir(source)):
        if not re.fullmatch(r'proof ?(\(\d{1,3}\))?\.json', name): continue
        item = source / name
        try:
            if not stat.S_ISREG(os.lstat(item).st_mode): raise ValueError('not a file')
            with open(item, 'rb') as f: raw = f.read(65537)
            good[raw] = minutes(raw)
            print('DOWNLOAD', name, 'fits')
        except (OSError, ValueError) as error: print('DOWNLOAD', name, 'skipped:', str(error)[:80])
    need(good, 'no download fits this plan. save proof.json again on the same page')
    need(len(good) == 1, 'two different proofs fit this plan. do not delete them')
    (data, left), = good.items()
    if there is None: place(final, data)
    need(read(final) == data, 'proof.json differs from the download')
    print('PLAN=' + str(HOME / 'plan.json')); print('PROOF=' + str(final)); print('OUTPUT=' + str(signed))
    if done: print('ALREADY_SIGNED do not sign again')
    print('PROOF_READY node5', digest(data), 'minutes', left)
try: main()
except Exception as error: raise SystemExit('STOP ' + type(error).__name__ + ' ' + str(error)[:120])
'@
& $python -B -c $code $repo $from.TrimEnd('\') $planSha
if ($LASTEXITCODE) { throw '중단: proof.json을 놓지 못했습니다. 파일을 지우지 말고 위의 STOP 줄을 알립니다' }
}
