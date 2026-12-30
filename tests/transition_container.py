"""Disposable Linux bind mounts and TLS context across a trust-root change."""
import hashlib
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
from uuid import uuid4


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def issue(path, name):
    root, leaf = path / (name + "-ca"), path / name
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
        "-nodes", "-keyout", str(root) + ".key", "-out", str(root) + ".pem",
        "-subj", "/CN=" + name, "-days", "1", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
        "-nodes", "-keyout", str(leaf) + ".key", "-out", str(leaf) + ".csr",
        "-subj", "/CN=localhost")
    run("openssl", "x509", "-req", "-in", str(leaf) + ".csr", "-CA", str(root) + ".pem",
        "-CAkey", str(root) + ".key", "-set_serial", "1", "-days", "1",
        "-extfile", str(path / "extensions"), "-out", str(leaf) + ".pem")


def test_mounts(path):
    name = "transition-fixture-" + uuid4().hex
    live = path / "live"
    live.mkdir()
    (path / "extensions").write_text("subjectAltName=DNS:localhost\nextendedKeyUsage=serverAuth\n")
    for label in ("before", "after"):
        issue(path, label)

    def install(label):
        for suffix in ("pem", "key"):
            tmp = live / ("tmp." + suffix)
            tmp.write_bytes((path / (label + "." + suffix)).read_bytes())
            os.replace(tmp, live / ("server." + suffix))

    install("before")
    (live / "serve.py").write_text(
        "import socket, ssl\nc=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\n"
        "c.load_cert_chain('/live/server.pem','/live/server.key')\n"
        "s=socket.create_server(('0.0.0.0',8443))\nwhile True:\n"
        " a,_=s.accept()\n try:\n  with c.wrap_socket(a,server_side=True): pass\n"
        " except ssl.SSLError: a.close()\n")
    def start():
        run("docker", "run", "-d", "--name", name, "-p", "127.0.0.1::8443",
            "-v", str(live) + ":/live:ro", "-v", str(live / "server.pem") + ":/single:ro",
            "python:3.12-alpine", "python", "/live/serve.py")
        return int(run("docker", "port", name, "8443/tcp").rsplit(":", 1)[1])

    def peer(label, port):
        context = ssl.create_default_context(cafile=str(path / (label + "-ca.pem")))
        for attempt in range(50):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
                    with context.wrap_socket(sock, server_hostname="localhost") as tls:
                        return tls.getpeercert(binary_form=True)
            except (ConnectionRefusedError, ConnectionResetError, ssl.SSLEOFError):
                if attempt == 49:
                    raise
                time.sleep(.1)

    try:
        port = start()
        before = peer("before", port)
        install("after")
        assert peer("before", port) == before
        single, directory = run("docker", "exec", name, "sha256sum", "/single", "/live/server.pem").splitlines()
        assert single.split()[0] == hashlib.sha256((path/"before.pem").read_bytes()).hexdigest()
        assert directory.split()[0] == hashlib.sha256((path/"after.pem").read_bytes()).hexdigest()
        run("docker", "rm", "-f", name)
        port = start()
        assert peer("after", port) != before
        try:
            peer("before", port)
        except ssl.SSLCertVerificationError:
            pass
        else:
            raise AssertionError("superseded trust still accepted")
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        test_mounts(Path(scratch))
    print("PASSED tests/transition_container.py::test_mounts")  # The release verdict reads this line.
