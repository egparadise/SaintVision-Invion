"""One disposable loopback MinIO. Never accept a bucket or endpoint from the operator."""
import hashlib
import json
import os
import subprocess
from uuid import uuid4

from inv.s3_client import S3Client, S3Config, UrlLibTransport, _authorization


def check(versioned):
    bucket = "s11-contract-" + uuid4().hex
    config = S3Config("http://127.0.0.1:9000", bucket, os.environ["AWS_ACCESS_KEY_ID"],
                      os.environ["AWS_SECRET_ACCESS_KEY"], "us-east-1")
    key = "only-this-probe"
    client = S3Client(config)
    assert client.create_bucket().status == 200

    def api(action, *more):
        result = subprocess.run(["aws", "--endpoint-url", config.endpoint, "s3api", action,
                                 "--bucket", bucket, *more, "--output", "json"],
                                capture_output=True, timeout=20)
        if result.returncode:
            raise RuntimeError(action + " failed")
        return json.loads(result.stdout or b"{}")

    if versioned:
        api("put-bucket-versioning", "--versioning-configuration", "Status=Enabled")
        assert api("get-bucket-versioning")["Status"] == "Enabled"
    data = b"owned probe"
    assert client.put(key, data, hashlib.sha256(data).hexdigest()).status == 200
    initial = client.get(key)
    assert initial.status == 200 and initial.body == data
    etag = initial.headers["etag"]
    alternate = b"second attempt must never win"
    second = client.put(key, alternate, hashlib.sha256(alternate).hexdigest())
    unchanged = client.get(key)
    print("versioned", versioned, "If-None-Match replay", second.status,
          "original intact", unchanged.body == data, flush=True)
    assert second.status == 412 and unchanged.body == data and unchanged.headers["etag"] == etag

    class Conditional(UrlLibTransport):
        def request(self, method, url, headers, body):
            assert method == "DELETE"
            del headers["authorization"]
            headers["if-match"] = self.expected
            headers["authorization"] = _authorization(config, method, "/" + bucket + "/" + key, headers, body)
            return super().request(method, url, headers, body)

    transport = Conditional()
    conditional = S3Client(config, transport=transport)
    transport.expected = '"' + '0' * 32 + '"'
    assert etag != transport.expected
    wrong = conditional.delete(key).status
    after = client.get(key)
    preserved = after.status == 200 and after.body == data and after.headers["etag"] == etag
    print("versioned", versioned, "wrong If-Match", wrong, "unchanged", preserved, flush=True)
    if preserved:
        transport.expected = etag
        print("matching If-Match", conditional.delete(key).status, flush=True)
    versions = api("list-object-versions", "--prefix", key)
    remaining = len(versions.get("Versions", []))
    markers = len(versions.get("DeleteMarkers", []))
    print("retained versions", remaining, "delete markers", markers, flush=True)
    assert client.head(key).status == 404
    assert (remaining, markers) == ((1, 1) if versioned else (0, 0))
    return wrong == 412 and preserved


if __name__ == "__main__":
    checks = [check(flag) for flag in (False, True)]
    assert all(checks), "Conditional deletion unsupported: keep production cleanup disabled"
