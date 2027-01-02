"""Loopback-only SSH fixture inside the hosted disposable fleet mount namespace."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import socket
import subprocess
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization as fmt


@contextmanager
def split_transport(python, receiver, node, root):
    if (os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or os.geteuid() != 0
            or os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
            or not all(p.is_absolute() and re.fullmatch(r"[/a-zA-Z0-9_.-]+", str(p))
                       for p in (python, receiver, root))
            or receiver.name != "node_contribution_receiver.py"):
        raise ValueError("disposable hosted namespace required")
    from node_transition_approval import secure, NODE
    secure(receiver)
    secure(root.parent)
    if not NODE.fullmatch(node):
        raise ValueError("fixture node required")
    root.mkdir(mode=0o700)
    Path("/run/sshd").mkdir(exist_ok=True, mode=0o755)
    sock = socket.socket()  # bound but not listening, so nothing else is given this port before its server starts
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    def pair(name):
        key = Ed25519PrivateKey.generate()
        path = root/name
        with path.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(key.private_bytes(fmt.Encoding.PEM, fmt.PrivateFormat.OpenSSH, fmt.NoEncryption()))
        return key.public_key().public_bytes(fmt.Encoding.OpenSSH, fmt.PublicFormat.OpenSSH).decode()

    process = None
    try:
        host = pair("host")
        client = pair("client")
        (root/"known").write_text("overlap-"+node+" "+host+"\n")
        (root/"authorized").write_text(
            f'restrict,command="{python} -E -s -B {receiver}" {client}\n')
        config = root/"sshd_config"
        config.write_text(f"""ListenAddress 127.0.0.1
Port {port}
PidFile {root}/pid
HostKey {root}/host
AuthorizedKeysFile {root}/authorized
PermitRootLogin forced-commands-only
UsePAM yes
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitUserEnvironment no
PermitUserRC no
DisableForwarding yes
PermitTTY no
AllowUsers root
LogLevel QUIET
""")
        process = subprocess.Popen(["/usr/sbin/sshd", "-D", "-f", str(config)],
                                   env={"PATH":"/usr/sbin:/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("isolated sshd unavailable")
            if (root/"pid").exists():
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("isolated sshd unavailable")
        yield dict(host="127.0.0.1", port=port, user="root",
                   knownHosts=str(root/"known"), identity=str(root/"client"))
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for name in ("host", "client", "authorized"):
            (root/name).unlink(missing_ok=True)
