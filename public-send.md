# S3 공개 파일 송신 준비

PC4의 복원과 임시 열쇠 제거를 마치고 네 대의 접속표를 확인한 뒤, gather 전에 쓴다. Linux는 NB-T0과 NB-T1을 붙인 root 셸이다. 블록은 송신 폴더를 준비하고 각 파일의 SHA-256을 PUBLIC_FILE에 표시한다. 정답은 PUBLIC_READY와 해당 번호다. Linux에서는 종료 코드 0도 확인한다. 끊겼으면 같은 입력으로 다시 한다. Linux에서 쓰다가 끊긴 .pending- 임시 파일은 전송 대상이 아니다. 직접 이름을 바꾸거나 지우지 않는다. 다른 내용이 있으면 지우지 말고 중단한다. 받는 쪽의 지문은 만든 PC 화면에서 적는다.

### NB-360

PC3에서 파일 올리기를 켤 때만 NB-188c request 직후 실행한다. PC5에서 Invoke-SvRound carry를 실행한 뒤 PC2의 NB-188b sign에 REQUEST=/etc/saintvision/handover/gateway/request.csr와 PC3 화면의 REQUEST_SHA256을 넣는다.

```bash
( start || exit
[ "$(id -u)" = 0 ] || { echo "중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙이세요" >&2; exit 2; }
umask 077
NEW='<NB-188c request의 NEW>'
REQUEST_SHA256='<PC3의 REQUEST_SHA256>'
"${PYTHON_BIN:?}" -I -B - "$NEW" "$REQUEST_SHA256" <<'PY'
import hashlib, os, stat, sys, tempfile
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
def need(ok):
    if not ok:
        raise SystemExit('중단: 공개 파일의 경로, 권한, 형식 또는 지문이 다릅니다')
def checked(p, mode):
    need(p.is_absolute() and '..' not in p.parts)
    for q in reversed(p.parents):
        s = q.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
    s = p.lstat()
    need(s.st_uid == 0 and stat.S_IMODE(s.st_mode) == mode)
    if mode == 0o700:
        need(stat.S_ISDIR(s.st_mode))
    else:
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= 65536)
        return p.read_bytes()
def sha(data):
    return hashlib.sha256(data).hexdigest()
source = Path(sys.argv[1])
checked(source, 0o700)
group = 'gateway'
raw = checked(source / 'request.csr', 0o600)
need(sha(raw) == sys.argv[2])
csr = x509.load_pem_x509_csr(raw)
key = csr.public_key()
need(csr.public_bytes(ser.Encoding.PEM) == raw and csr.is_signature_valid
     and isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1))
items = {'request.csr': raw}
home = Path('/etc/saintvision/handover')
for parent in (Path('/etc'), home.parent):
    s = parent.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
for folder in (home, home / group):
    folder.mkdir(mode=0o700, exist_ok=True)
    checked(folder, 0o700)
for name, raw in items.items():
    path = folder / name
    if os.path.lexists(path):
        need(checked(path, 0o600) == raw)
for name, raw in items.items():
    path = folder / name
    if not os.path.lexists(path):
        fd, tmp = tempfile.mkstemp(dir=folder, prefix='.pending-')
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            import ctypes
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            if rename(-100, os.fsencode(tmp), -100, os.fsencode(path), 1) != 0:  # RENAME_NOREPLACE
                raise OSError(ctypes.get_errno(), 'public file not published')
        finally:
            Path(tmp).unlink(missing_ok=True)
    need(checked(path, 0o600) == raw)
    print('PUBLIC_FILE', path, sha(raw))
PY
sync -f /etc/saintvision/handover
echo 'PUBLIC_READY 360'
)
```

### NB-361

PC2에서 파일 올리기를 켤 때만 NB-188b sign 뒤 실행한다. PC5에서 Invoke-SvRound carry를 실행한다. PC3의 NB-188c apply에서 CERT=/etc/saintvision/handover/gateway/fullchain.pem, CA=/etc/saintvision/handover/gateway/ca.pem으로 지정하고 PC2 화면의 CERT_SHA256과 CA_SHA256을 쓴다. NEW는 요청서를 만든 원래 폴더다.

```bash
( start || exit
[ "$(id -u)" = 0 ] || { echo "중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙이세요" >&2; exit 2; }
umask 077
OUT='<PC2의 STORAGE_CERT_READY 뒤 결과 폴더>'
CERT_SHA256='<PC2의 CERT_SHA256>'
CA_SHA256='<PC2의 CA_SHA256>'
"${PYTHON_BIN:?}" -I -B - "$OUT" "$CERT_SHA256" "$CA_SHA256" <<'PY'
import hashlib, os, stat, sys, tempfile
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
def need(ok):
    if not ok:
        raise SystemExit('중단: 공개 파일의 경로, 권한, 형식 또는 지문이 다릅니다')
def checked(p, mode):
    need(p.is_absolute() and '..' not in p.parts)
    for q in reversed(p.parents):
        s = q.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
    s = p.lstat()
    need(s.st_uid == 0 and stat.S_IMODE(s.st_mode) == mode)
    if mode == 0o700:
        need(stat.S_ISDIR(s.st_mode))
    else:
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= 65536)
        return p.read_bytes()
def sha(data):
    return hashlib.sha256(data).hexdigest()
source = Path(sys.argv[1])
checked(source, 0o700)
group = 'gateway'
items = {}
for name, pin in zip(('fullchain.pem', 'ca.pem'), sys.argv[2:4]):
    raw = checked(source / name, 0o600)
    need(sha(raw) == pin)
    cert = x509.load_pem_x509_certificate(raw)
    need(cert.public_bytes(ser.Encoding.PEM) == raw and
         cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca == (name == 'ca.pem'))
    items[name] = raw
x509.load_pem_x509_certificate(items['fullchain.pem']).verify_directly_issued_by(cert)
home = Path('/etc/saintvision/handover')
for parent in (Path('/etc'), home.parent):
    s = parent.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
for folder in (home, home / group):
    folder.mkdir(mode=0o700, exist_ok=True)
    checked(folder, 0o700)
for name, raw in items.items():
    path = folder / name
    if os.path.lexists(path):
        need(checked(path, 0o600) == raw)
for name, raw in items.items():
    path = folder / name
    if not os.path.lexists(path):
        fd, tmp = tempfile.mkstemp(dir=folder, prefix='.pending-')
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            import ctypes
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            if rename(-100, os.fsencode(tmp), -100, os.fsencode(path), 1) != 0:  # RENAME_NOREPLACE
                raise OSError(ctypes.get_errno(), 'public file not published')
        finally:
            Path(tmp).unlink(missing_ok=True)
    need(checked(path, 0o600) == raw)
    print('PUBLIC_FILE', path, sha(raw))
PY
sync -f /etc/saintvision/handover
echo 'PUBLIC_READY 361'
)
```

### NB-362

PC5에서 두 키를 만든 본인 계정의 Windows PowerShell 5.1 창에서 실행한다. 폴더 권한 검사에서 거절되면 폴더를 지우거나 권한을 임의로 바꾸지 말고 총괄에게 알린다. NB-136c와 NB-146의 지문을 바꾸지 않는다. Invoke-SvRound carry 뒤 PC1~4의 NB-147a는 ROLE=operator, SRC=/etc/saintvision/handover/stop-key/operator.pub로 한다. PC3에서만 한 번 더 ROLE=owner, SRC=/etc/saintvision/handover/mode-key/operator.pub로 한다. PIN은 각각 PC5의 stop-key와 mode-key 줄의 SPKI다.

```powershell
& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$repo = '<후보 저장소 폴더의 절대 경로>'
$stopPin = '<NB-136c 지문>'
$modePin = '<NB-146 ENABLE_KEY_READY 지문>'
if (($python+$repo) -match '[<>]' -or $stopPin -cnotmatch '^[0-9a-f]{64}$' -or $modePin -cnotmatch '^[0-9a-f]{64}$' -or $stopPin -eq $modePin) { throw '중단: 경로와 두 지문을 확인하세요' }
$code = @'
import os, sys, subprocess, hashlib
from pathlib import Path
sys.path[:0] = [sys.argv[1], str(Path(sys.argv[1]).parent / 'deploy/lan')]
from node_bootstrap_windows import TRUST, secure
from node_issuance_authority import append
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
def need(ok):
    if not ok:
        raise SystemExit('public key check failed')
def read(p):
    need(secure(p, owner_only=True).is_file() and 0 < p.stat().st_size <= 512)
    return p.read_bytes()
def sha(raw):
    return hashlib.sha256(raw).hexdigest()
home = secure(TRUST) / 'handover'
items = []
for group, root, pin in [('stop-key', TRUST, sys.argv[2]), ('mode-key', TRUST / 'approval-mode', sys.argv[3])]:
    src = root / 'writer-operator'
    raw = read(src / 'operator.pub')
    key = ser.load_pem_public_key(raw)
    fmt = ser.PublicFormat.SubjectPublicKeyInfo
    need(isinstance(key, Ed25519PublicKey) and key.public_bytes(ser.Encoding.PEM, fmt) == raw)
    need(sha(key.public_bytes(ser.Encoding.DER, fmt)) == pin and read(src / 'operator.spki-sha256') == (pin + '\n').encode())
    items.append((home / group / 'operator.pub', raw, pin))
home.mkdir(exist_ok=True)
need(secure(home).is_dir())
for path, raw, pin in items:
    folder = path.parent
    if not os.path.lexists(folder):
        shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        create = r'''
$ErrorActionPreference = 'Stop'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
$acl.SetOwner($sid)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
[IO.Directory]::CreateDirectory($env:SV_PUBLIC_FOLDER, $acl) | Out-Null
'''
        subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', create],
                       env=dict(os.environ, SV_PUBLIC_FOLDER=str(folder)), check=True)
    need(secure(folder, owner_only=True).is_dir())
    if os.path.lexists(path):
        need(read(path) == raw)
for path, raw, pin in items:
    if not os.path.lexists(path):
        tmp = path.with_name('.public-' + os.urandom(16).hex())
        append(tmp, raw)
        os.rename(tmp, path)
    need(read(path) == raw)
    print('PUBLIC_FILE', path.parent.name, sha(raw), 'SPKI', pin)
'@
& $python -I -B -c $code (Join-Path $repo 'tools') $stopPin $modePin
if ($LASTEXITCODE -ne 0) { throw '중단: 두 역할의 공개키, 지문과 폴더 권한을 확인하세요' }
'PUBLIC_READY 362'
}
```

### NB-363

PC3의 NB-145 뒤 실행한다. PC5에서 Invoke-SvRound carry를 실행한다. PC2의 NB-147a에 ROLE=product, SRC=/etc/saintvision/handover/product-key/product.pub를 넣는다. PC5의 NB-147b에서 $src에는 %USERPROFILE%\SaintVisionIssuance\handover\product-key\product.pub의 실제 절대 경로를 적는다. 두 PC 모두 PC3의 PRODUCT_KEY_READY 지문을 쓴다. PC3 자신은 원본 OUT의 product.pub를 쓴다.

```bash
( start || exit
[ "$(id -u)" = 0 ] || { echo "중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙이세요" >&2; exit 2; }
umask 077
OUT='<PC3 NB-145의 OUT>'
PIN='<PC3 PRODUCT_KEY_READY 지문>'
"${PYTHON_BIN:?}" -I -B - "$OUT" "$PIN" <<'PY'
import hashlib, os, stat, sys, tempfile
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
def need(ok):
    if not ok:
        raise SystemExit('중단: 공개 파일의 경로, 권한, 형식 또는 지문이 다릅니다')
def checked(p, mode):
    need(p.is_absolute() and '..' not in p.parts)
    for q in reversed(p.parents):
        s = q.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
    s = p.lstat()
    need(s.st_uid == 0 and stat.S_IMODE(s.st_mode) == mode)
    if mode == 0o700:
        need(stat.S_ISDIR(s.st_mode))
    else:
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= 65536)
        return p.read_bytes()
def sha(data):
    return hashlib.sha256(data).hexdigest()
source = Path(sys.argv[1])
checked(source, 0o700)
group = 'product-key'
raw = checked(source / 'product.pub', 0o600)
key = ser.load_pem_public_key(raw)
fmt = ser.PublicFormat.SubjectPublicKeyInfo
need(isinstance(key, ed25519.Ed25519PublicKey) and key.public_bytes(ser.Encoding.PEM, fmt) == raw)
need(sha(key.public_bytes(ser.Encoding.DER, fmt)) == sys.argv[2])
print('PRODUCT_SPKI', sys.argv[2])
items = {'product.pub': raw}
home = Path('/etc/saintvision/handover')
for parent in (Path('/etc'), home.parent):
    s = parent.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
for folder in (home, home / group):
    folder.mkdir(mode=0o700, exist_ok=True)
    checked(folder, 0o700)
for name, raw in items.items():
    path = folder / name
    if os.path.lexists(path):
        need(checked(path, 0o600) == raw)
for name, raw in items.items():
    path = folder / name
    if not os.path.lexists(path):
        fd, tmp = tempfile.mkstemp(dir=folder, prefix='.pending-')
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            import ctypes
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            if rename(-100, os.fsencode(tmp), -100, os.fsencode(path), 1) != 0:  # RENAME_NOREPLACE
                raise OSError(ctypes.get_errno(), 'public file not published')
        finally:
            Path(tmp).unlink(missing_ok=True)
    need(checked(path, 0o600) == raw)
    print('PUBLIC_FILE', path, sha(raw))
PY
sync -f /etc/saintvision/handover
echo 'PUBLIC_READY 363'
)
```
