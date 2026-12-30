"""Prove that the configured private checkout root can allocate durable storage."""
import os
import secrets

from .problem import CanonicalProblem, SYS_PREREQUISITES_UNAVAILABLE


def prepare(working, workspace_id):
    from inv.errors import DomainError

    if working is None:
        raise CanonicalProblem(SYS_PREREQUISITES_UNAVAILABLE, 503, "workspace storage is not configured", retryable=False)
    try:
        with working.locked() as directory:
            # Actual checkout generations are created by WorkspaceAPI on demand.
            # Prove private, same-device write, sync, read and cleanup first.
            name = ".prepare-" + secrets.token_hex(16)
            content = workspace_id.encode("ascii") + secrets.token_bytes(32)
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                working.check(os.fstat(fd), device=working.identity[0])
                if os.write(fd, content) != len(content):
                    raise OSError("short write")
                os.fsync(fd)
                os.fsync(directory)
                if os.pread(fd, len(content)+1, 0) != content:
                    raise OSError("readback differs")
            finally:
                os.close(fd)
                os.unlink(name, dir_fd=directory)
                os.fsync(directory)
    except (OSError, DomainError) as exc:
        raise CanonicalProblem(SYS_PREREQUISITES_UNAVAILABLE, 503, "workspace storage is unavailable", retryable=True) from exc
