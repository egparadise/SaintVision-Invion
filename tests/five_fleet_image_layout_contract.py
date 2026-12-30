"""Check the exact layout in reproducible OCI layers before Docker integration."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from node_image_approval_layout import LINK, TARGET, layout_digest
from package_node_candidate import image


def test_candidate_layer_has_only_binary_and_fixed_link():
    data, meta = image(b"synthetic-binary", "c"*40)
    assert image(b"synthetic-binary", "c"*40) == (data, meta)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        layer = json.load(archive.extractfile("manifest.json"))[0]["Layers"][0]
        raw = archive.extractfile(layer).read()
    assert layout_digest(io.BytesIO(raw)) == meta["approvalPathSHA256"]
    with tarfile.open(fileobj=io.BytesIO(raw)) as rootfs:
        assert set(rootfs.getnames()) == {"etc", "etc/saintvision", LINK, "inv-node"}
        assert rootfs.getmember(LINK).linkname == TARGET
        assert hashlib.sha256(rootfs.extractfile("inv-node").read()).hexdigest() == meta["executable"]


@pytest.mark.parametrize("defect", ["missing", "outside", "writable-parent", "foreign-owner", "duplicate", "embedded"])
def test_invalid_image_trust_metadata_is_refused(defect):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for directory in ("etc", "etc/saintvision"):
            entry = tarfile.TarInfo(directory)
            entry.type = tarfile.DIRTYPE
            entry.mode = 0o777 if defect == "writable-parent" else 0o755
            archive.addfile(entry)
        if defect != "missing":
            entry = tarfile.TarInfo(LINK)
            entry.type = tarfile.SYMTYPE
            entry.linkname = "/state/approval" if defect == "outside" else TARGET
            entry.uid = 1000 if defect == "foreign-owner" else 0
            archive.addfile(entry)
            if defect == "duplicate":
                archive.addfile(entry)
        if defect == "embedded":
            archive.addfile(tarfile.TarInfo("config/transition-approval/operator.pub"))
    out.seek(0)
    with pytest.raises(ValueError):
        layout_digest(out)
