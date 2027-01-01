"""Verify the private recovery set before the first fixed-layout renewal finalization."""
import hashlib
import json
import os
import stat
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import HEX, NODE, TRUST, digest, require, secure, unique

PURPOSE = "saintvision/node-fixed-first-finalization/v4"
CONFIRM = "finalize-fixed-v4"


def verify_private_backup(directory, name, expected, *, authenticate=None):
    """Keep directory descriptors pinned and hash the exact private inode."""
    require(directory.is_absolute() and directory == Path(os.path.normpath(directory))
            and ".." not in directory.parts, "unsafe backup directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as files:
        fd = os.open("/", flags)
        files.callback(os.close, fd)
        for component in directory.parts[1:]:
            fd = os.open(component, flags, dir_fd=fd)
            files.callback(os.close, fd)
            info = os.fstat(fd)
            require(info.st_uid == 0 and not info.st_mode & 0o022, "unprotected backup ancestor")
        require(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700, "backup directory must be private")
        backup = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        with os.fdopen(backup, "rb") as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_uid == 0 and before.st_nlink == 1
                    and stat.S_IMODE(before.st_mode) in (0o400, 0o600) and before.st_size > 0,
                    "backup must be a private nonempty regular file")
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if authenticate is not None:
                stream.seek(0)
                authenticate(name, stream)
            after = os.fstat(stream.fileno())
            bound = os.stat(name, dir_fd=fd, follow_symlinks=False)
            def identity(item):
                return item.st_dev, item.st_ino, item.st_size, item.st_ctime_ns, item.st_mtime_ns
            require(identity(before) == identity(after) == identity(bound) and actual == expected,
                    "backup changed or digest differs")
            return before.st_dev, before.st_ino


def signed_document(raw, signature, purpose, trust, *, at=None):
    require(len(raw) <= 32768, "oversized fixed-layout approval")
    key = serialization.load_pem_public_key(secure(trust / "operator.pub").read_bytes())
    require(isinstance(key, Ed25519PublicKey), "unexpected backup approval key")
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    require(secure(trust / "operator.spki-sha256").read_text("ascii").strip() == digest(spki),
            "backup approval pin differs")
    key.verify(signature, purpose.encode("ascii") + b"\0" + raw)
    approval = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(approval, dict) and approval.get("purpose") == purpose,
            "unexpected fixed-layout approval purpose")
    expires = datetime.fromisoformat(approval["expires"].replace("Z", "+00:00"))
    require(expires.tzinfo == timezone.utc and (at if at is not None else datetime.now(timezone.utc)) < expires,
            "fixed-layout approval expired")
    return approval


def check_cutover(*, confirmation, raw, signature, directory, operation, tenant, epoch, nodes,
                  previous_batch, trust=TRUST, authenticate=None):
    require(confirmation == CONFIRM, "first fixed finalization requires explicit confirmation")
    approval = signed_document(raw, signature, PURPOSE, trust)
    require(set(approval) == {"purpose", "operation", "tenant", "epoch", "nodes", "previousBatch",
                              "expires", "beforeTransition", "backups"}, "unexpected backup approval fields")
    require((approval["purpose"], approval["operation"], approval["tenant"], approval["epoch"],
             approval["previousBatch"]) == (PURPOSE, operation, tenant, epoch, previous_batch)
            and HEX.fullmatch(previous_batch) and approval["beforeTransition"] is True,
            "backup approval scope differs")
    require(nodes and len(set(nodes)) == len(nodes) and all(NODE.fullmatch(n) for n in nodes)
            and approval["nodes"] == sorted(nodes), "backup membership differs")
    names = {"control-db.dump"} | {f"{n}-{role}.tar" for n in nodes for role in ("config", "state")}
    backups = approval["backups"]
    require(isinstance(backups, dict) and set(backups) == names
            and all(isinstance(v, str) and HEX.fullmatch(v) for v in backups.values()),
            "incomplete recovery set")
    identities = {verify_private_backup(directory, name, backups[name], authenticate=authenticate)
                  for name in sorted(names)}
    require(len(identities) == len(names), "backup roles share an inode")
    return digest(raw)

@contextmanager
def retained_backups(directory, expected):
    """Hold every ciphertext inode through signer publication, checking names and contents again."""
    directory = secure(directory)
    require(directory.is_dir() and stat.S_IMODE(directory.stat().st_mode)==0o700, "private backup directory required")
    with ExitStack() as stack:
        dfd=os.open(directory,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
        stack.callback(os.close,dfd)
        members={}
        def identity(st):
            return (st.st_dev,st.st_ino,st.st_size,st.st_ctime_ns,st.st_mtime_ns)
        for name,pin in expected.items():
            require(name not in ("",".","..") and Path(name).name==name and HEX.fullmatch(pin),"invalid inventory entry")
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=dfd)
            stream=stack.enter_context(os.fdopen(fd,"rb"))
            st=os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and
                    stat.S_IMODE(st.st_mode) in (0o400,0o600) and st.st_size>0,"unsafe retained backup")
            members[name]=(stream,identity(st),pin)
        def check(*, contents=False):
            require(os.path.samestat(os.fstat(dfd),secure(directory).stat()),"backup directory replaced")
            if contents:
                for stream,_,pin in members.values():
                    stream.seek(0)
                    require(hashlib.file_digest(stream,"sha256").hexdigest()==pin,"retained backup digest differs")
            for name,(stream,before,_) in members.items():
                require(identity(os.fstat(stream.fileno()))==before==
                        identity(os.stat(name,dir_fd=dfd,follow_symlinks=False)),"retained backup changed")
        check(contents=True)
        yield check
