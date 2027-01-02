"""Linux NB-199 gateway against the existing API. No extra backend."""
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import zipfile

from screen import active, sha

assert os.geteuid() != 0 and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
home = Path("/tmp/trial-screen")
assert home.stat().st_uid == os.getuid() and home.stat().st_mode & 0o077 == 0
rev, issuer = sys.argv[1:]
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                "-keyout", "localhost.key", "-out", "localhost.pem"], cwd=home, check=True,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
shutil.copy(home/"localhost.pem", home/"ca.pem")
shutil.copy("/etc/nginx/mime.types", home/"mime.types")
for name in ("portal-gateway.conf.template", "nginx.conf"):
    shutil.copy(Path("deploy/release/nginx")/name, home/name)
root = Path("apps/web/dist")
files = {p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
with zipfile.ZipFile(home/"1.zip", "w") as archive:
    for name in files:
        archive.write(root/name, name)
data = (home/"1.zip").read_bytes()
manifest = dict(schemaVersion="1.0.0", codeSHA=rev, workflow="frontend.yml", runId=1, runAttempt=1,
                artifactName="saintvision-web-dist", artifactId=1, zipFile="1.zip", zipSHA256=sha(data),
                zipBytes=len(data), fileCount=len(files), files=files)
(home/"web.json").write_text(json.dumps(manifest))
shutil.copy(root/"auth-config.js", home/"auth-config.js")
site = dict(issuer=issuer, revision=rev, webHash=sha((home/"web.json").read_bytes()), pc3="127.0.0.1",
            leaf=sha(ssl.PEM_cert_to_DER_cert((home/"localhost.pem").read_text())),
            pins={"auth-config.js": files["auth-config.js"]})
with active(home, site, shutil.which("ssh"), shutil.which("nginx")) as (ssh, ng):
    print("GATEWAY_READY", flush=True)
    assert sys.stdin.readline() == "close\n"
    assert ssh.poll() is None and ng.poll() is None
assert ssh.poll() is not None and ng.poll() is not None
