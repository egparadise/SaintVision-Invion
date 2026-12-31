"""Shared authenticated business calls for the disposable enrollment rehearsals."""


def register(call, node):
    response = call("POST", "/v1/storage/contributions",
                    {"nodeId": node, "declaredPath": "/contribution", "mode": "read_only"}, status=201)
    row = response.json()["contribution"]
    assert row["status"] == "pending" and row["normalizedPath"] == "/contribution"
    return row["contributionId"]


def finish(call, base, contribution, size, baseline):
    location = call("POST", base + "/storage/locations", {
        "contributionId": contribution, "kind": "dataset", "relativePath": "data.bin",
        "byteSize": size, "name": "enrollment", "version": "1"}, status=201).json()["locationId"]
    baseline(location)
    run = call("POST", base + "/runs", {}, status=201).json()["runId"]
    return call("POST", f"{base}/runs/{run}/storage-samples", {"contributionId": contribution},
                status=201).json()
