"""Loopback SSH lab only. Five synthetic participants in the simulated CP database."""
from hashlib import sha256


def roster(batch, action):
    if batch != sha256(b"test-batch").hexdigest() or action not in ("install", "finalize"):
        raise ValueError("unexpected fixture publication")
    return dict(batch=batch, action=action, active=["nod_"+str(i)*26 for i in range(1, 6)], closed=[])
