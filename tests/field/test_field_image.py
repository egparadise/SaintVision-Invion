"""Paste the image loading block with the real reviewed archive and with altered deliveries."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from terminal import Terminal, block, expect

PACKAGE, SHA = Path(os.environ["FIELD_PACKAGE"]), os.environ["FIELD_SHA"]


@pytest.fixture
def delivery(tmp_path):
    for name in ("evidence.json", "workload-image.tar"):
        shutil.copyfile(PACKAGE / name, tmp_path / name)
    return tmp_path


def evidence(folder, **changes):
    data = json.loads((folder / "evidence.json").read_text())
    (folder / "evidence.json").write_text(json.dumps(data | changes))
    return data


def paste(folder, label, code, *words, sha=SHA):
    with Terminal(folder) as t:
        return expect("image load " + label, t.paste(block("image-load", {"최종 SHA": sha})), code, *words, asked=0)


def test_loads_the_reviewed_image(delivery):
    data = evidence(delivery)
    subprocess.run(["docker", "image", "rm", "-f", data["tag"]], capture_output=True)
    out = paste(delivery, "", 0, "workload-image.tar: OK", "/inv-supervisor")
    assert out.splitlines()[-1].split()[0] in (data["imageId"], data["manifest"])
    paste(delivery, "again", 0)


def test_refuses_another_delivery(delivery):
    data = evidence(delivery)
    paste(delivery, "another revision", 1, sha="0" * 40)
    paste(delivery, "blank revision", 1, "최종 SHA 미지정", sha="")
    with (delivery / "workload-image.tar").open("r+b") as archive:
        archive.seek(4096)
        byte = archive.read(1)
        archive.seek(4096)
        archive.write(bytes([byte[0] ^ 1]))
    out = paste(delivery, "altered archive", 1, "workload-image.tar: FAILED")
    assert "Loaded image" not in out
    (delivery / "workload-image.tar").unlink()
    (delivery / "workload-image.tar").symlink_to(PACKAGE / "workload-image.tar")
    paste(delivery, "linked archive", 1)
    (delivery / "workload-image.tar").unlink()
    shutil.copyfile(PACKAGE / "workload-image.tar", delivery / "workload-image.tar")
    evidence(delivery, imageId="sha256:" + "0" * 64, manifest="sha256:" + "1" * 64)
    paste(delivery, "another image id", 1, "다릅니다. 진행하지 않습니다.")
    assert data["tag"]
