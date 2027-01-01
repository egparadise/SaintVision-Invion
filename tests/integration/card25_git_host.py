"""A real Git server inside the runner, behind the fixed GitHub address that the product uses.

The product only speaks GitHub's object API to api.github.com over verified TLS, so a plain Git
server cannot answer it. Here `git daemon` is the remote Git server. This front only translates the
six calls of the product into Git: it fetches before every read and publishes with a real push that
the server refuses unless the branch is still at the expected commit. It keeps no answers of its own.
The product's network, TLS, parsing and checksum code runs unchanged. What stays a stand-in is the
GitHub API itself and the account behind the token.
"""
import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import subprocess
import tempfile
from threading import Lock, Thread
import time

WHO = {"GIT_AUTHOR_NAME": "card25", "GIT_AUTHOR_EMAIL": "card25@invalid.example",
       "GIT_COMMITTER_NAME": "card25", "GIT_COMMITTER_EMAIL": "card25@invalid.example",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}


def git(where, *args, data=None, env=None, ok=True):
    done = subprocess.run(["git", "-C", str(where), *args], input=data, capture_output=True,
                          env={**os.environ, **WHO, **(env or {})}, timeout=20)
    if ok and done.returncode:
        raise RuntimeError(f"git {args[0]}: {done.stderr.decode(errors='replace')[-300:]}")
    return done if not ok else done.stdout.decode()


def create_remote(root, repository, branch, files):
    """The empty remote gets its first commit by an ordinary push from an ordinary clone."""
    bare, seed = Path(root) / "served" / (repository + ".git"), Path(root) / "seed"
    bare.mkdir(parents=True)
    git(bare, "init", "-q", "--bare")
    for key, value in (("receive.fsckObjects", "true"), ("receive.denyNonFastForwards", "true"),
                       ("receive.denyDeletes", "true")):
        git(bare, "config", key, value)
    git(bare, "symbolic-ref", "HEAD", "refs/heads/" + branch)
    seed.mkdir()
    git(seed, "init", "-q")
    git(seed, "config", "core.autocrlf", "false")
    return bare, push(seed, str(bare), branch, files, "First commit")


def push(clone, remote, branch, files, message):
    for name, text in files.items():
        (Path(clone) / name).write_text(text, encoding="utf-8", newline="\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", message)
    git(clone, "push", "-q", remote, "HEAD:refs/heads/" + branch)
    return git(clone, "rev-parse", "HEAD").strip()


class Front:
    def __init__(self, root, remote, repository, token):
        self.remote, self.repository, self.token = remote, repository, token
        self.local = Path(root) / "front.git"
        self.local.mkdir()
        git(self.local, "init", "-q", "--bare")
        self.lock, self.calls = Lock(), []

    def fetch(self):
        git(self.local, "fetch", "-q", "--prune", self.remote, "+refs/heads/*:refs/remotes/o/*")

    def read(self, path):
        prefix = f"/repos/{self.repository}/git/"
        if not path.startswith(prefix):
            return 404, {"message": "Not Found"}
        kind, _, rest = path[len(prefix):].partition("/")
        self.fetch()
        if kind == "ref" and re.fullmatch("heads/[A-Za-z0-9_/-]+", rest):
            found = git(self.local, "rev-parse", "-q", "--verify", "refs/remotes/o/" + rest[6:], ok=False)
            if found.returncode:
                return 404, {"message": "Not Found"}
            sha = found.stdout.decode().strip()
            return 200, {"ref": "refs/" + rest, "object": {"type": "commit", "sha": sha}}
        rest, _, query = rest.partition("?")
        types = {"commits": "commit", "trees": "tree", "blobs": "blob"}
        if kind not in types or not re.fullmatch("[0-9a-f]{40}", rest):
            return 404, {"message": "Not Found"}
        known = git(self.local, "cat-file", "-t", rest, ok=False)
        if known.returncode or known.stdout.decode().strip() != types[kind]:
            return 404, {"message": "Not Found"}
        if kind == "commits":
            head, _, message = git(self.local, "cat-file", "commit", rest).partition("\n\n")
            lines = [line.split(" ", 1) for line in head.splitlines()]
            return 200, {"sha": rest, "tree": {"sha": next(v for k, v in lines if k == "tree")},
                         "parents": [{"sha": v} for k, v in lines if k == "parent"],
                         "message": message.removesuffix("\n")}
        if kind == "trees":
            assert query == "recursive=1", query
            entries = []
            for line in git(self.local, "ls-tree", "-r", "-t", "-l", "-z", rest).split("\0")[:-1]:
                meta, name = line.split("\t", 1)
                mode, what, sha, size = meta.split()
                entries.append({"path": name, "mode": mode, "type": what, "sha": sha,
                                **({"size": int(size)} if what == "blob" else {})})
            return 200, {"sha": rest, "tree": entries, "truncated": False}
        raw = git(self.local, "cat-file", "blob", rest, ok=False).stdout
        return 200, {"sha": rest, "size": len(raw), "encoding": "base64",
                     "content": base64.encodebytes(raw).decode()}

    def publish(self, body):
        value = body["variables"]["input"]
        assert "createCommitOnBranch" in body["query"]
        assert value["branch"]["repositoryNameWithOwner"] == self.repository
        branch, expected = value["branch"]["branchName"], value["expectedHeadOid"]
        assert re.fullmatch("[A-Za-z0-9_/-]+", branch) and re.fullmatch("[0-9a-f]{40}", expected)
        self.fetch()
        with tempfile.TemporaryDirectory() as box:
            env = {"GIT_INDEX_FILE": str(Path(box) / "index"), "GIT_DIR": str(self.local), "GIT_WORK_TREE": box}
            git(self.local, "read-tree", expected, env=env)
            for item in value["fileChanges"].get("deletions", []):
                git(self.local, "update-index", "--force-remove", "--", item["path"], env=env)
            for item in value["fileChanges"].get("additions", []):
                sha = git(self.local, "hash-object", "-w", "--stdin",
                          data=base64.b64decode(item["contents"], validate=True)).strip()
                git(self.local, "update-index", "--add", "--cacheinfo", f"100644,{sha},{item['path']}", env=env)
            tree = git(self.local, "write-tree", env=env).strip()
        message = value["message"]["headline"] + "\n\n" + value["message"]["body"]
        commit = git(self.local, "commit-tree", tree, "-p", expected, "-F", "-", data=message.encode()).strip()
        ref = "refs/heads/" + branch
        sent = git(self.local, "push", "-q", f"--force-with-lease={ref}:{expected}", self.remote,
                   f"{commit}:{ref}", ok=False)
        if sent.returncode:
            # GitHub answers a stale expected commit with 200 and an errors list.
            return 200, {"data": {"createCommitOnBranch": None}, "errors": [
                {"type": "STALE_DATA", "message": "Expected branch to point to " + expected}]}
        return 200, {"data": {"createCommitOnBranch": {
            "clientMutationId": value["clientMutationId"], "commit": {"oid": commit}}}}

    def answer(self, method, path, headers, raw):
        if headers.get("Authorization") != "Bearer " + self.token:
            status, value = 401, {"message": "Bad credentials"}
        elif method == "GET":
            status, value = self.read(path)
        elif path == "/graphql":
            status, value = self.publish(json.loads(raw))
        else:
            status, value = 404, {"message": "Not Found"}
        self.calls.append({"method": method, "path": path, "status": status,
                           "refused": bool(value.get("errors"))})
        return status, json.dumps(value).encode()


@contextmanager
def serve(front, certificate, key, port=443):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, method):
            size = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(size)
            with front.lock:
                try:
                    status, body = front.answer(method, self.path, self.headers, raw)
                except Exception as error:  # A broken translation must be seen, never look like GitHub.
                    front.calls.append({"method": method, "path": self.path, "status": 500,
                                        "frontError": f"{type(error).__name__}: {error}"[:300]})
                    status, body = 500, b"{}"
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply("GET")

        def do_POST(self):
            self.reply("POST")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@contextmanager
def daemon(root, log, port=9418):
    """Git's own server; it accepts pushes only on the loopback address of this runner."""
    base = Path(root) / "served"
    with open(log, "ab") as out:
        process = subprocess.Popen(
            ["git", "daemon", "--verbose", "--export-all", "--enable=receive-pack", "--reuseaddr",
             f"--base-path={base}", "--listen=127.0.0.1", f"--port={port}", str(base)],
            stdout=out, stderr=out, env={**os.environ, **WHO}, start_new_session=True)
    try:
        for _ in range(50):
            assert process.poll() is None, Path(log).read_text(errors="replace")[-500:]
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("git daemon did not listen")
        yield f"git://127.0.0.1:{port}"
    finally:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(5)


def certificates(folder):
    """A certificate authority for this runner only, and the certificate of the fixed host name."""
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    from cryptography.x509.oid import NameOID

    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)

    def make(name, issuer, signer, public, *extensions):
        built = (x509.CertificateBuilder().subject_name(name).issuer_name(issuer).public_key(public)
                 .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
                 .not_valid_after(now + timedelta(hours=3)))
        for extension, critical in extensions:
            built = built.add_extension(extension, critical)
        return built.sign(signer, hashes.SHA256())

    root_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    root = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "card25 runner only")])
    host = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.github.com")])
    ca = make(root, root, root_key, root_key.public_key(), (x509.BasicConstraints(True, 0), True))
    leaf = make(host, root, root_key, key.public_key(), (x509.BasicConstraints(False, None), True),
                (x509.SubjectAlternativeName([x509.DNSName("api.github.com")]), False))
    (folder / "ca.crt").write_bytes(ca.public_bytes(Encoding.PEM))
    (folder / "host.crt").write_bytes(leaf.public_bytes(Encoding.PEM))
    path = folder / "host.key"
    path.touch(mode=0o600)
    path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))


if __name__ == "__main__":
    import sys
    certificates(sys.argv[1])
