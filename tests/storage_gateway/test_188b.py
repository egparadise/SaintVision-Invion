"""NB-188b with real OpenSSL. Linux (root, real terminal) or Git Bash (owner checks and terminal stood in)."""
import hashlib, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
BLOCK = (HERE / "NB-188b.sh").read_text("utf-8")
T0 = re.search(r"### NB-T0.*?```bash\n(.*?)```", (HERE / "00-terminal.md").read_text("utf-8"), re.S)[1]
WIN = os.name == "nt"
BASH = r"C:\Program Files\Git\bin\bash.exe" if WIN else "/bin/bash"
PASS = "correct horse battery staple"
home = Path(tempfile.mkdtemp(prefix="nb188b"))
p = lambda x: subprocess.run([BASH, "-c", 'cygpath -u "$1"', "-", str(x)], capture_output=True, text=True).stdout.strip() if WIN else str(x)
base = home / "base"; base.mkdir(); base.chmod(0o755)
CA = p(base) + "/storage-ca"
results = []
def sh(text, *args):
    if WIN:
        script = home / "script.sh"; script.write_text("export PATH=/usr/bin:$PATH\n" + text, "utf-8", newline="\n")
        return subprocess.run([BASH, str(script), *args], capture_output=True, text=True, encoding="utf-8")
    return subprocess.run([BASH, "-c", text, "-", *args], capture_output=True, text=True, encoding="utf-8")
def block(step, words=(), request="", digest="", ca=CA, before=""):
    text = BLOCK.replace("<ca 또는 sign>", step).replace("HOME_CA='/etc/saintvision/storage-ca'", f"HOME_CA='{ca}'")
    if step == "sign":
        text = re.sub(r"REQUEST='<.*?>'", f"REQUEST='{request}'", text); text = re.sub(r"REQUEST_SHA256='<.*?>'", f"REQUEST_SHA256='{digest}'", text)
    feed = "".join(w + "\n" for w in words)
    if WIN:  # no root and no POSIX modes here: only these two answers and the terminal are stood in
        answers = home / "tty"; answers.write_text(feed, "utf-8", newline="\n")
        text = text.replace("</dev/tty", "<&9")
        fake = ('id() { echo 0; }\nstat() { case "${*: -1}" in */ca-key.pem) echo 0:600;; *storage-ca*) echo 0:700;; *) echo 0:755;; esac; }\n'
                'sync() { :; }\n')
        return sh(f"export MSYS2_ARG_CONV_EXCL='*'\n{T0}\n{fake}{before}\nexec 9<'{p(answers)}'\n{text}")
    import pty, select
    pid, fd = pty.fork()
    if pid == 0:
        os.execv(BASH, [BASH, "--norc", "-c", T0 + "\n" + before + "\n" + text])
    out = b""; sent = 0; prompts = 0
    while True:
        try: chunk = os.read(fd, 4096)
        except OSError: break
        if not chunk: break
        out += chunk; prompts = len(re.findall(r"(?:암호|않게|다르게|번 더)[^\n]*: ", out.decode("utf-8", "ignore")))
        while sent < min(prompts, len(words)):
            os.write(fd, (words[sent] + "\n").encode()); sent += 1
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return subprocess.CompletedProcess([], code, out.decode("utf-8", "replace"), "")
def check(name, ok, seen=""):
    results.append(ok); print("PASS" if ok else "FAIL", "|", name, "" if ok else "| " + str(seen)[-900:])
def said(r): return r.stdout + r.stderr
def csr(name, subject, ext, alg="EC -pkeyopt ec_paramgen_curve:P-256"):
    d = home / name; d.mkdir()
    (d / "c.cnf").write_text("[req]\ndistinguished_name=dn\nprompt=no\n" + ("req_extensions=e\n" if ext else "") + f"[dn]\n{subject}\n[e]\n{ext}\n", newline="\n")
    r = sh(f"cd '{p(d)}' && openssl genpkey -algorithm {alg} -out key.pem && openssl req -new -config c.cnf -key key.pem -out request.csr")
    assert r.returncode == 0, r.stderr
    return p(d / "request.csr"), hashlib.sha256((d / "request.csr").read_bytes()).hexdigest()
N = "storage.sv.internal"
r = block("ca", ["short", "short"]); check("짧은 암호 거절", "16바이트" in said(r) and not (base / "storage-ca").exists(), said(r))
r = block("ca", [PASS, PASS + "x"]); check("두 암호가 다르면 거절", "두 암호가 다릅니다" in said(r) and not (base / "storage-ca").exists(), said(r))
r = block("ca", [PASS, PASS]); check("CA 만들기", r.returncode == 0 and "STORAGE_CA_READY" in said(r), said(r))
before = {f.name: f.read_bytes() for f in (base / "storage-ca").iterdir() if f.is_file()}
r = block("ca", [PASS, PASS]); check("두 번째 CA 거절, 파일 그대로", r.returncode == 3 and before == {f.name: f.read_bytes() for f in (base / "storage-ca").iterdir() if f.is_file()}, said(r))
r = sh(f"openssl x509 -in '{CA}/ca.pem' -noout -text"); t = re.sub(r"\s+", " ", r.stdout)
check("CA의 제한", all(x in t for x in ("Name Constraints: critical Permitted: DNS:" + N, "Excluded: DNS:." + N + " IP:0.0.0.0/0.0.0.0", "CA:TRUE, pathlen:0", "Basic Constraints: critical", "TLS Web Server Authentication", "Key Usage: critical Certificate Sign")), t)
check("CA 키는 암호로 잠김", b"ENCRYPTED PRIVATE KEY" in before["ca-key.pem"])
good = csr("good", "CN=" + N, "subjectAltName=DNS:" + N)
bad = {"다른 이름": ("CN=other.sv.internal", "subjectAltName=DNS:other.sv.internal"), "이름 두 개": ("CN=" + N, f"subjectAltName=DNS:{N},DNS:evil.internal"),
       "IP 추가": ("CN=" + N, f"subjectAltName=DNS:{N},IP:10.0.0.1"), "IP만": ("CN=" + N, "subjectAltName=IP:10.0.0.1"), "노드 URI 추가": ("CN=" + N, f"subjectAltName=DNS:{N},URI:spiffe://saintvision.ai/x"),
       "하위 CA 요청": ("CN=" + N, f"subjectAltName=DNS:{N}\nbasicConstraints=CA:TRUE"), "클라이언트용 요청": ("CN=" + N, f"subjectAltName=DNS:{N}\nextendedKeyUsage=clientAuth"), "하위 도메인": ("CN=" + N, f"subjectAltName=DNS:a.{N}"), "대체 이름 없음": ("CN=" + N, ""), "점 자리에 다른 글자": ("CN=" + N, "subjectAltName=DNS:storageXsv.internal")}
for i, (name, (s, e)) in enumerate(bad.items()):
    q = csr(f"bad{i}", s, e); r = block("sign", [PASS], *q); check("서명 거절: " + name, r.returncode == 2 and "서명하지 않았습니다" in said(r), said(r))
q = csr("rsa", "CN=" + N, "subjectAltName=DNS:" + N, "RSA -pkeyopt rsa_keygen_bits:2048"); r = block("sign", [PASS], *q); check("서명 거절: RSA 키", r.returncode == 2, said(r))
r = block("sign", [PASS], good[0], "0" * 64); check("해시가 다르면 거절", "해시와 다릅니다" in said(r), said(r))
r = block("sign", [PASS + "!"], *good); check("틀린 암호 거절, 결과 없음", r.returncode == 1 and not list((base / "storage-ca/issued").iterdir()), said(r))
r = block("sign", [PASS], *good); check("서명", r.returncode == 0 and "STORAGE_CERT_READY" in said(r), said(r))
out = next((base / "storage-ca/issued").iterdir(), None)
check("작업 폴더와 암호가 남지 않음", not list((base / "storage-ca").glob("work.*")) and not list(base.glob("storage-ca.new*")) and PASS not in said(r) and not any(PASS.encode() in f.read_bytes() for f in base.rglob("*") if f.is_file()))
# A terminal that traces, exports everything and already exports the variable names; every child openssl writes its environment down.
spy = home / "spy"; spy.mkdir(); (spy / "openssl").write_text('#!/bin/sh\nenv >>"$SPY"\nprintf "%s\\n" "$@" >>"$SPY"\nexec /usr/bin/openssl "$@"\n', newline="\n"); (spy / "openssl").chmod(0o755)
noisy = f"export SPY='{p(home / 'seen')}' PATH='{p(spy)}':$PATH WORD=old two=old; set -a; set -x"
q = csr("noisy", "CN=" + N, "subjectAltName=DNS:" + N); r = block("sign", [PASS], *q, before=noisy); r2 = block("ca", [PASS, PASS], ca=CA + "-noisy", before=noisy); seen = (home / "seen").read_text("utf-8", "replace") if (home / "seen").exists() else ""
check("추적과 자동 내보내기를 켠 터미널에서도 암호가 새지 않음", r.returncode == r2.returncode == 0 and "+ start" in said(r) and seen.count("SPY=") > 8 and PASS not in said(r) + said(r2) + seen and "WORD=" not in seen, said(r) + said(r2))
r = block("sign", [PASS], *good); check("같은 요청 두 번 거절", r.returncode == 3, said(r))
import datetime
from cryptography import x509
ca, leaf = (x509.load_pem_x509_certificate((out / n).read_bytes()) for n in ("ca.pem", "fullchain.pem"))
days = lambda c: (c.not_valid_after_utc - c.not_valid_before_utc).days
check("수명 365일과 90일", (days(ca), days(leaf)) == (365, 90), (days(ca), days(leaf)))
# Even a signature made outside the block must not be believed: sign other things with the real CA key.
def forced(name, san, extra="basicConstraints=critical,CA:FALSE", eku="serverAuth"):
    d = home / name; d.mkdir(); (d / "e").write_text(f"{extra}\nkeyUsage=critical,digitalSignature{',keyCertSign' if 'TRUE' in extra else ''}\nextendedKeyUsage={eku}\nsubjectAltName={san}\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n", newline="\n")
    (d / "c.cnf").write_text("[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=forced\n", newline="\n")
    r = sh(f"cd '{p(d)}' && openssl ecparam -name prime256v1 -genkey -noout -out key.pem && openssl req -new -key key.pem -config c.cnf -out r.csr && openssl x509 -req -sha256 -days 5 -in r.csr -CA '{CA}/ca.pem' -CAkey '{CA}/ca-key.pem' -passin 'pass:{PASS}' -set_serial 7 -extfile e -out c.pem")
    assert (d / "c.pem").exists(), r.stderr
    return d
import socket, ssl, threading
def shake(cert, key, name, chain=None):
    srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); f = home / "chain.pem"; f.write_bytes(Path(cert).read_bytes() + (Path(chain).read_bytes() if chain else b"")); srv.load_cert_chain(f, key)
    ls = socket.create_server(("127.0.0.1", 0)); 
    def serve():
        c, _ = ls.accept()
        try: srv.wrap_socket(c, server_side=True).close()
        except OSError: c.close()
    th = threading.Thread(target=serve); th.start()
    try:
        with ssl.create_default_context(cafile=str(out / "ca.pem")).wrap_socket(socket.create_connection(ls.getsockname(), 5), server_hostname=name): return "accepted"
    except ssl.SSLCertVerificationError as e: return e.verify_message
    finally: th.join(); ls.close()
v = shake(out / "fullchain.pem", home / "good/key.pem", N); check("실제 TLS: 맞는 인증서 통과", v == "accepted", v)
for name, san, host in (("다른 이름", "DNS:other.sv.internal", "other.sv.internal"), ("하위 이름", f"DNS:a.{N}", f"a.{N}"), ("맞는 이름에 하위 이름 추가", f"DNS:{N},DNS:a.{N}", N), ("IP", "IP:127.0.0.1", "127.0.0.1"), ("맞는 이름에 다른 이름 추가", f"DNS:{N},DNS:evil.internal", N)):
    d = forced("f" + str(len(results)), san); v = shake(d / "c.pem", d / "key.pem", host); check("블록을 거치지 않은 서명도 TLS에서 거절: " + name, v != "accepted" and "subtree" in v, v)
d = forced("fclient", "DNS:" + N, eku="clientAuth"); v = shake(d / "c.pem", d / "key.pem", N); check("블록을 거치지 않은 서명도 TLS에서 거절: 클라이언트용", v != "accepted", v)
sub = forced("fsub", "DNS:" + N, "basicConstraints=critical,CA:TRUE"); leafd = home / "fleaf"; leafd.mkdir(); (leafd / "e").write_text(f"subjectAltName=DNS:{N}\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n", newline="\n")
sh(f"cd '{p(leafd)}' && openssl ecparam -name prime256v1 -genkey -noout -out key.pem && openssl req -new -key key.pem -config '{p(home / 'good/c.cnf')}' -out r.csr && openssl x509 -req -days 5 -in r.csr -CA '{p(sub)}/c.pem' -CAkey '{p(sub)}/key.pem' -set_serial 8 -extfile e -out c.pem")
v = shake(leafd / "c.pem", leafd / "key.pem", N, sub / "c.pem"); check("하위 CA가 서명한 것도 TLS에서 거절", v != "accepted", v)
shutil.rmtree(home)
print(f"NB188B {sum(results)}/{len(results)}"); sys.exit(not all(results))
