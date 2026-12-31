"""Disposable, loopback-only forced command protocol test with temporary keys."""
from pathlib import Path
import sys
import tempfile
import os
import subprocess
import shutil
from datetime import datetime, timezone, timedelta
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization as fmt
from contribution_split_transport import split_transport
import node_contribution_control as cp
import node_contribution_wire as wire
from node_transition_approval import TRUST, HEX
from node_contribution_approval import canonical

assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0
assert not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
assert not TRUST.exists()
with tempfile.TemporaryDirectory(dir="/root") as t:
    base=Path(t)
    ctl=Ed25519PrivateKey.generate()
    name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"fixture")])
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ctl.public_key())
          .serial_number(1).not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(minutes=10))
          .sign(ctl,None))
    (base/"public.pem").write_bytes(cert.public_bytes(fmt.Encoding.PEM))
    for folder in ("new","old"):
        (base/folder).mkdir(mode=0o700)
    node="nod_"+"B"*26
    site=dict(tenant="t",epoch="e",node=node,owner="u",contribution="stc_"+"A"*26,
              previousRoot=str(base/"old"),workerRoot=str(base/"new"),controlCertificate=str(base/"public.pem"))
    TRUST.mkdir(parents=True,mode=0o700)
    (TRUST/"contribution-worker.json").write_bytes(canonical(site))
    for folder in ("tools","deploy/lan"):
        target=base/folder
        target.mkdir(parents=True)
        for f in Path(folder).glob("*.py"):
            shutil.copyfile(f,target/f.name)
    receiver=base/"tools/node_contribution_receiver.py"
    with split_transport(Path(sys.executable),receiver,node,base/"fixture") as transport:
        argv=cp.command(dict(transport=transport,node=node))
        def invoke(command):
            return subprocess.run(command, input=b"{}\n",capture_output=True,timeout=15,
                                  env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent"})
        first=invoke(argv)
        assert first.returncode == 1, ("unexpected exit", first.returncode)
        import io
        assert HEX.fullmatch(wire.receive(io.BytesIO(first.stdout))["session"])
        for alternate in ("overlap-fixed","contribution-fixed extra"):
            refused=invoke(argv[:-1]+[alternate])
            assert refused.returncode == 1 and not refused.stdout
        print("forced-command-only: passed")
        other_key=Ed25519PrivateKey.generate().public_key().public_bytes(fmt.Encoding.OpenSSH,fmt.PublicFormat.OpenSSH)
        Path(transport["knownHosts"]).write_bytes(("overlap-"+node+" ").encode()+other_key+b"\n")
        refused=invoke(argv)
        assert refused.returncode == 255 and not refused.stdout
        print("pinned-host-only: passed")
    (TRUST/"contribution-worker.json").unlink()
    TRUST.rmdir()
