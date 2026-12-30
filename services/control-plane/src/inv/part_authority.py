"""Use a short-lived attestation written by the independent storage administrator."""

import hashlib
import json
import os
import stat
import time

from .errors import DomainError


def scope(provider):
    c = provider.client.config
    return {"endpoint": c.endpoint, "bucket": c.bucket, "prefix": provider.prefix,
            "writer": hashlib.sha256(c.access_key.encode()).hexdigest()}


def require_exclusive_writer(provider):
    try:
        path = os.environ["INV_PART_WRITER_PROOF"]
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                    or info.st_size > 4096 or info.st_nlink != 1):
                raise ValueError
            proof = json.load(stream)
        issued = proof.pop("checkedAt")
        if (type(issued) is int and 0 <= time.time() - issued < 60 and
                proof == {"scope": scope(provider), "versioning": "never", "exclusive": True}):
            return
    except (KeyError, TypeError, ValueError, AttributeError, OSError):
        pass
    raise DomainError("STORE-0001", "Storage cleanup authority unavailable", 503, True)
