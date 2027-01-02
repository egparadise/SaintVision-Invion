"""Write and read one storage account without a pause until told to stop. Prints counts only."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time

from inv.s3_client import S3Client, S3Config

endpoint, bucket, prefix, stop = sys.argv[1:5]
user, password = sys.stdin.readline().strip(), sys.stdin.readline().strip()
done, errors, kinds, gap, last = 0, 0, set(), 0.0, time.monotonic()
while not Path(stop).exists():
    data = secrets.token_bytes(2048)
    key = f"{prefix}/loop/{secrets.token_hex(12)}"
    try:
        client = S3Client(S3Config(endpoint, bucket, user, password, "us-east-1"))
        put, got = client.put(key, data, hashlib.sha256(data).hexdigest()), client.get(key)
        assert put.status == 200 and got.status == 200 and got.body == data, f"{put.status}/{got.status}"
        done, gap, last = done + 1, max(gap, time.monotonic() - last), time.monotonic()
    except Exception as error:
        errors += 1
        kinds.add(type(error).__name__ + " " + str(error)[:60])
    time.sleep(0.1)
print(json.dumps(dict(done=done, errors=errors, kinds=sorted(kinds), longestSeconds=round(gap, 2))), flush=True)
os._exit(0)
