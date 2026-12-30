"""Install an independently pinned public approval key in a stopped node's config bind."""
import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import secrets
import stat

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def protected_directory(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("absolute protected path required")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("public trust parent must be under root control")
        return fd
    except BaseException:
        os.close(fd)
        raise


def install(config, public, expected_pin):
    if os.geteuid() != 0:
        raise PermissionError("root required")
    key = serialization.load_pem_public_key(public)
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("Ed25519 approval public key required")
    spki = serialization.PublicFormat.SubjectPublicKeyInfo
    digest = hashlib.sha256(key.public_bytes(serialization.Encoding.DER, spki)).hexdigest()
    if digest != expected_pin:
        raise ValueError("independently confirmed public key fingerprint differs")
    files = {"operator.pub": key.public_bytes(serialization.Encoding.PEM, spki),
             "operator.spki-sha256": (digest + "\n").encode("ascii")}
    parent = protected_directory(config)
    stage = ".approval-" + secrets.token_hex(12)
    try:
        os.mkdir(stage, 0o700, dir_fd=parent)
        folder = os.open(stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
        try:
            for name, data in files.items():
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                with os.fdopen(os.open(name, flags, 0o600, dir_fd=folder), "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fchown(out.fileno(), 0, 1000)
                    os.fchmod(out.fileno(), 0o440)
                    os.fsync(out.fileno())
            os.fchown(folder, 0, 1000)
            os.fchmod(folder, 0o750)
            os.fsync(folder)
            # RENAME_NOREPLACE preserves existing installations, including dangling links.
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            if rename(parent, stage.encode(), parent, b"transition-approval", 1):
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code))
            os.fsync(parent)
        finally:
            os.close(folder)
            try:
                cleanup = os.open(stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
            except FileNotFoundError:
                pass
            else:
                try:
                    for name in files:
                        try:
                            os.unlink(name, dir_fd=cleanup)
                        except FileNotFoundError:
                            pass
                finally:
                    os.close(cleanup)
                os.rmdir(stage, dir_fd=parent)
    finally:
        os.close(parent)
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--confirmed-spki-sha256", required=True)
    args = parser.parse_args()
    # Read only a single explicitly designated regular public file.
    directory = protected_directory(args.public_key.parent)
    try:
        fd = os.open(args.public_key.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096 or info.st_nlink != 1:
                raise ValueError("invalid public key source")
            public = source.read(4097)
    finally:
        os.close(directory)
    print(install(args.config, public, args.confirmed_spki_sha256))
