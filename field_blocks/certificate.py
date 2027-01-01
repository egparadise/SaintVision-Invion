"""Line 1015. Real nginx gateway, real store, real certificates. Root, disposable runner only."""
import hashlib, os, pathlib, shutil, subprocess
from terminal import Terminal, block, check, finish

assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
REPO, WORK = "/opt/field/product", pathlib.Path("/opt/field/tls-work")
LIVE, CA = pathlib.Path("/etc/saintvision/upload/tls"), pathlib.Path("/etc/saintvision/upload/ca.pem")
WORK.mkdir(mode=0o700)


def run(*args, **kw): return subprocess.run(list(map(str, args)), check=True, capture_output=True, text=True, **kw).stdout.strip()


def authority(name):
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "60", "-subj", "/CN=" + name,
        "-keyout", WORK / (name + ".key"), "-out", WORK / (name + ".pem"))


def issue(folder, *, days=60, host="storage.sv.internal", ca="root"):
    folder = pathlib.Path(folder); folder.mkdir(parents=True, mode=0o700)
    run("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=" + host, "-keyout", folder / "key.pem", "-out", WORK / "csr")
    (WORK / "ext").write_text(f"subjectAltName=DNS:{host}\nextendedKeyUsage=serverAuth\n")
    run("openssl", "x509", "-req", "-days", days, "-CA", WORK / (ca + ".pem"), "-CAkey", WORK / (ca + ".key"), "-CAcreateserial",
        "-in", WORK / "csr", "-extfile", WORK / "ext", "-out", folder / "fullchain.pem")
    return folder


def files(folder): return [hashlib.sha256((pathlib.Path(folder) / n).read_bytes()).hexdigest() for n in ("fullchain.pem", "key.pem")]


def served():
    out = subprocess.run("openssl s_client -connect 127.0.0.1:9444 -servername storage.sv.internal </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256",
                         shell=True, capture_output=True, text=True).stdout.strip()
    return out


def fingerprint(folder): return run("openssl", "x509", "-in", pathlib.Path(folder) / "fullchain.pem", "-noout", "-fingerprint", "-sha256")


authority("root"); authority("stranger")
CA.parent.mkdir(parents=True, mode=0o700); shutil.copy(WORK / "root.pem", CA); CA.chmod(0o644)
issue(LIVE)
(CA.parent / "tls.env").write_text(f"INV_UPLOAD_PROXY_IMAGE={os.environ['PROXY']}\nINV_UPLOAD_TLS_DIR={LIVE}\nINV_UPLOAD_NETWORK=field_saintvision-net\nINV_UPLOAD_CA={CA}\n")
(CA.parent / "tls.env").chmod(0o600)
run("docker", "compose", "--env-file", CA.parent / "tls.env", "-p", "sv-upload-tls", "-f", REPO + "/deploy/intranet/storage/upload-tls.compose.yml", "up", "-d", "--wait")
run("curl", "--noproxy", "*", "--retry", "20", "--retry-all-errors", "--retry-delay", "1", "--resolve", "storage.sv.internal:9444:127.0.0.1", "--cacert", CA,
    "-fsS", "https://storage.sv.internal:9444/minio/health/live")
original, first = files(LIVE), fingerprint(LIVE)
check("the gateway serves the first certificate", served() == first, served())
n = 0


def rotate(next_folder, *, old=None, unset=()):
    """A new terminal for every attempt, with the two values exported as the block's comment says."""
    global n; n += 1
    old = pathlib.Path(old or WORK / f"old{n}"); old.mkdir(mode=0o700, exist_ok=True)
    t = Terminal(); t.paste("cd " + REPO)
    for name, value in (("NEXT", next_folder), ("OLD", old)):
        if name not in unset: t.paste(f"export {name}='{value}'")
    rc, out = t.paste(block("certificate")); t.close()
    return rc, out, old


def refused(name, *args, **kw):
    rc, out, old = rotate(*args, **kw)
    check("refused: " + name, rc not in (0, None) and "\nUPLOAD_TLS_ROTATE_OK" not in out and files(LIVE) == original and served() == first, (rc, out))
    return out, old


good = issue(WORK / "good")
refused("NEXT not exported", good, unset=("NEXT",)); refused("OLD not exported", good, unset=("OLD",))
_, old = refused("valid for only ten days", issue(WORK / "short", days=10)); check("nothing was copied before that refusal", not list(old.iterdir()))
refused("another host name", issue(WORK / "name", host="unrelated.invalid"))
used = WORK / "used"; shutil.copytree(good, used); refused("OLD already holds a certificate", good, old=used)
git = lambda *a: run("git", "-C", REPO, *a)
head = git("rev-parse", "HEAD"); script = pathlib.Path(REPO, "deploy/intranet/storage/rotate-upload-tls.sh"); text = script.read_bytes()
git("checkout", "-q", "HEAD~1"); refused("another commit", good); git("checkout", "-q", head)
extra = pathlib.Path(REPO, "left-behind"); extra.write_text("x"); refused("a file left in the checkout", good); extra.unlink()
git("update-index", "--assume-unchanged", str(script.relative_to(REPO))); script.write_bytes(text + b"# changed\n")
out, _ = refused("a changed script that git does not show", good); check("the hash line names the script", "rotate-upload-tls.sh: FAILED" in out, out)
script.write_bytes(text); git("update-index", "--no-assume-unchanged", str(script.relative_to(REPO)))
check("the checkout is clean again", git("status", "--porcelain") == "" and git("rev-parse", "HEAD") == head)
_, old = refused("signed by another authority: put in place, found bad, put back", issue(WORK / "stranger-leaf", ca="stranger")); check("the first certificate was kept in OLD", files(old) == original)
mixed = issue(WORK / "mixed"); shutil.copy(good / "key.pem", mixed / "key.pem")
_, old = refused("key of another certificate: nginx refuses, put back", mixed); check("the first certificate was kept in OLD again", files(old) == original)
rc, out, old = rotate(good)
check("replaced", rc == 0 and "\nUPLOAD_TLS_ROTATE_OK" in out, (rc, out))
check("the new files are in place and the old ones are kept", files(LIVE) == files(good) and files(old) == original)
check("the gateway serves the new certificate", served() == fingerprint(good) != first, served())
check("modes", [oct((LIVE / f).stat().st_mode & 0o777) for f in ("key.pem", "fullchain.pem")] == ["0o600", "0o644"])
finish()
