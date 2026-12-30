import base64
import hashlib
from uuid import uuid4

import pytest

from inv.errors import DomainError
from inv.ids import new_id
from inv.live_checkpoint import MARKER, enabled, unpack
from inv.workspace_files import canonical


def file(path, data=b"1"):
    return dict(
        path=path,
        executable=False,
        sizeBytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        dataBase64=base64.b64encode(data).decode(),
    )


def data(files):
    launch = dict(workspaceId=new_id("wsp"))
    raw = canonical(
        {
            "format": "workspace-snapshot:1",
            "workspaceId": launch["workspaceId"],
            "directories": [],
            "files": files,
        }
    )
    info = file("snapshot", raw)
    launch["workspaceInput"] = {k: info[k] for k in ("sizeBytes", "sha256", "dataBase64")}
    request = {k: str(uuid4()) for k in ("commandId", "claimId", "instanceId")}
    request["sequence"] = 1
    return (
        request,
        launch,
        {**request, **launch["workspaceInput"], "inputSha256": info["sha256"]},
        raw,
    )


def test_participation_requires_the_exact_file():
    assert not enabled({})
    for path, value in [("other", b"1"), (MARKER, b"0"), (MARKER, b"1\n")]:
        assert not enabled(data([file(path, value)])[1])
    request, launch, reply, raw = data([file(MARKER)])
    assert enabled(launch)
    assert unpack(reply, request, launch) == raw


@pytest.mark.parametrize(
    "field",
    [
        "commandId",
        "claimId",
        "instanceId",
        "sequence",
        "sizeBytes",
        "inputSha256",
        "sha256",
        "dataBase64",
    ],
)
def test_exact_checkpoint_identity(field):
    req, launch, reply, _ = data([file("one")])
    reply[field] = {
        "sequence": 2,
        "inputSha256": "a" * 64,
        "sha256": "a" * 64,
        "sizeBytes": 1,
        "dataBase64": "MQ==",
    }.get(field, str(uuid4()))
    with pytest.raises(DomainError):
        unpack(reply, req, launch)


@pytest.mark.parametrize(
    "files",
    [
        [],
        [file("../outside")],
        [file("A"), file("a")],
        [file("absent/child")],
        [file("path") | {"link": "x"}],
        [file("path") | {"type": "fifo"}],
        [file("path") | {"sha256": "0" * 64}],
        [file("large", b"x" * 32769)],
        [file(str(i).zfill(3)) for i in range(129)],
    ],
)
def test_snapshot_boundaries(files):
    req, launch, reply, _ = data(files)
    with pytest.raises(DomainError):
        unpack(reply, req, launch)
