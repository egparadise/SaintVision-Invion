(
set -euo pipefail
export PATH=/usr/bin:/bin LC_ALL=C.UTF-8
umask 077
trap 'echo "종료 코드 $?"' EXIT
KEY_FILE='<NB-225a의 PC5 공개키 파일 절대 경로>'
KEY_FP='<PC5에서 대조한 SHA256: 지문>'
HOST_FP='<따로 보관한 PC1 호스트 SHA256: 지문>'
FROM='<PC5 내부망 IPv4>'
[ -z "${SSH_CONNECTION-}${SSH_CLIENT-}${SSH_TTY-}" ] && [ "$EUID" != 0 ] || { echo '중단: PC1 본체의 평소 계정에서만 합니다'; exit 2; }
p=$BASHPID
while [ "$p" -gt 1 ]; do
  name=$(ps -o comm= -p "$p")
  case "$name" in sshd*) echo '중단: 본체에서 로그인하세요'; exit 2;; esac
  p=$(ps -o ppid= -p "$p" | tr -d ' ')
done
/usr/bin/python3 -ISB - "$KEY_FILE" "$KEY_FP" "$HOST_FP" "$FROM" <<'PY'
from pathlib import Path
import hashlib, ipaddress, os, pwd, re, stat, subprocess, sys, tempfile, fcntl
def need(ok,why):
    if not ok: raise SystemExit("중단: "+why)
def fp(raw):
    r=subprocess.run(["ssh-keygen","-lf","-"],input=raw,capture_output=True)
    need(r.returncode==0 and len(r.stdout.splitlines())==1 and r.stdout.endswith(b"(ED25519)\n"),"공개키 형식")
    return r.stdout.split()[1].decode()
def checked(p,folder=False):
    st=p.lstat()
    need(p.resolve(strict=True)==p and st.st_uid==os.getuid() and not st.st_mode&0o022,"소유자와 경로 확인")
    need(stat.S_ISDIR(st.st_mode) if folder else stat.S_ISREG(st.st_mode) and st.st_nlink==1,"파일 형식이나 링크")
def ask(text,word):
    with open("/dev/tty",encoding="utf-8") as tty:
        print(text,flush=True)
        need(tty.readline().strip()==word,"확인하지 않았습니다")
keyfile,keyfp,host,addr=sys.argv[1:]
need(re.fullmatch(r"SHA256:[a-zA-Z0-9+/]{43}",keyfp) and re.fullmatch(r"SHA256:[a-zA-Z0-9+/]{43}",host),"지문 두 개 확인")
ip=ipaddress.IPv4Address(addr)
need(str(ip)==addr and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved),"PC5 주소")
home=Path(pwd.getpwuid(os.getuid()).pw_dir)
need(home==Path.home(),"계정 홈")
d=home/".ssh"
f=d/"authorized_keys"
for p in (home,d): checked(p,True)
checked(f)
src=Path(keyfile)
need(src.is_absolute() and src.resolve(strict=True)==src and src.is_file(),"공개키 파일")
pub=src.read_bytes()
need(len(pub.splitlines())==1 and pub.split()[:1]==[b"ssh-ed25519"] and fp(pub)==keyfp,"PC5 공개키")
key=pub.split()[1]
need(fp(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_bytes())==host,"PC1 호스트")
alt=d/"authorized_keys2"
if os.path.lexists(alt):
    checked(alt)
    need(key not in alt.read_bytes(),"authorized_keys2도 확인하세요")
approved=('from="'+addr+'",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ssh-ed25519 ').encode()+key+b" pc5-first"
with f.open("rb") as current:
    fcntl.flock(current,fcntl.LOCK_EX|fcntl.LOCK_NB)
    before=current.read()
    rows=before.split(b"\n")
    hits=[i for i,row in enumerate(rows) if key in row]
    need(len(hits)==1,"같은 공개키 한 줄만 처리합니다")
    i=hits[0]
    old=rows[i]
    if old==approved:
        print("PC1_KEY_ALREADY_RESTRICTED")
        raise SystemExit(0)
    need(old.split()[:2]==[b"ssh-ed25519",key] and fp(old+b"\n")==keyfp and old.count(key)==1,"옵션이 있거나 다른 형식입니다. 그대로 두고 알리세요")
    print("계정",pwd.getpwuid(os.getuid()).pw_name,"호스트",host,"공개키",keyfp)
    print("바꿀 줄",i+1,ascii(old))
    print("바꾼 뒤",ascii(approved))
    ask("PC1 본체에서 별도 로그인을 확인했고 이 한 줄만 보관하고 바꾸려면 RESTRICT를 적으세요","RESTRICT")
    rows[i]=approved
    after=b"\n".join(rows)
    backup=d/("before-pc5-"+hashlib.sha256(before).hexdigest()+".bak")
    def verify():
        checked(d,True)
        checked(f)
        if os.path.lexists(alt):
            checked(alt)
            need(key not in alt.read_bytes(),"authorized_keys2 변경")
        need(os.path.samestat(f.stat(),os.fstat(current.fileno())) and f.read_bytes()==before,"그사이 내용이 바뀌었습니다")
    folder=os.open(d,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
    def temp(data):
        with tempfile.NamedTemporaryFile(dir=d,delete=False) as out:
            out.write(data); out.flush(); os.fsync(out.fileno())
            return Path(out.name)
    verify()
    if not os.path.lexists(backup):
        q=temp(old+b"\n")
        try:
            import ctypes
            rename=ctypes.CDLL(None,use_errno=True).renameat2
            need(rename(-100,os.fsencode(q),-100,os.fsencode(backup),1)==0,"보관 파일을 새로 만들지 못했습니다")
        finally: q.unlink(missing_ok=True)
    checked(backup)
    need(stat.S_IMODE(backup.stat().st_mode)==0o600 and backup.read_bytes()==old+b"\n","보관 파일이 다릅니다")
    os.fsync(folder)
    print("PC1_BACKUP",backup,hashlib.sha256(backup.read_bytes()).hexdigest(),flush=True)
    tmp=temp(after)
    try:
        verify()
        os.replace(tmp,f)
        os.fsync(folder)
    finally: tmp.unlink(missing_ok=True)
    checked(f)
    need(f.read_bytes()==after,"교체 뒤 내용 확인이 필요합니다")
    print("PC1_KEY_RESTRICTED")
PY
)
