"""The product work image is packaged reproducibly and refuses anything unreviewed."""

import copy
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import package_workload_candidate as tool  # noqa: E402

REVISION = "a" * 40
SUPERVISOR = b"compiled supervisor"
DOCKERFILE = (ROOT / "deploy/workload/Dockerfile").read_text("utf-8")


def config():
    labels = dict(re.findall(r'^LABEL (\S+?)="([^"]+)"$', DOCKERFILE, re.M))
    return dict(Entrypoint=["/inv-supervisor"], User="65532:65532", Labels=labels,
                Env=["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"])


def files():
    return {"inv-supervisor": (SUPERVISOR, 0o755), "usr/local/bin/python3.12": (b"python", 0o755),
            "usr/lib/x86_64-linux-gnu/libc.so.6": (b"libc", 0o755),
            "usr/share/saintvision/contents.json": (b'{"python":"3.12.0"}', 0o644)}


def export(content, *, time=1, owner=0, reverse=False, extra=()):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as target:
        for name, (raw, mode) in sorted(content.items(), reverse=reverse):
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode, entry.mtime, entry.uid = len(raw), mode, time, owner
            target.addfile(entry, io.BytesIO(raw))
        for entry in extra:
            target.addfile(entry)
    stream.seek(0)
    return stream


def package(content=None, settings=None, **options):
    return tool.package(settings or config(), export(content or files(), **options), SUPERVISOR, REVISION)


def test_the_archive_depends_on_content_and_not_on_build_time_order_or_docker_places():
    places = []
    for name, kind in (("dev", tarfile.DIRTYPE), (".dockerenv", tarfile.REGTYPE), ("etc/hosts", tarfile.REGTYPE)):
        entry = tarfile.TarInfo(name)
        entry.type, entry.mode = kind, 0o755
        places.append(entry)
    first, evidence = package()
    second, again = package(time=99999, owner=1000, reverse=True, extra=places)
    assert first == second and evidence == again
    changed, other = package(files() | {"usr/local/bin/python3.12": (b"other", 0o755)})
    assert changed != first and other["imageId"] != evidence["imageId"]


def test_the_evidence_has_the_node_image_fields_and_matches_the_archive():
    data, evidence = package()
    from package_node_candidate import image
    node = image(b"node", REVISION)[1]
    assert node.keys() - {"approvalPathSHA256"} <= evidence.keys()
    assert evidence["tag"] == "localhost/sv-workload-candidate:" + REVISION
    assert evidence["archive"] == hashlib.sha256(data).hexdigest()
    assert evidence["executable"] == hashlib.sha256(SUPERVISOR).hexdigest()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        settings = json.load(archive.extractfile("blobs/sha256/" + evidence["imageId"][7:]))["config"]
    assert settings["User"] == "65532:65532" and settings["Entrypoint"] == ["/inv-supervisor"]
    assert settings["Labels"] == config()["Labels"] | {"org.opencontainers.image.revision": REVISION}
    assert f"FROM python@{evidence['base']} AS runtime" in DOCKERFILE


@pytest.mark.parametrize("name", ["probe", "usr/bin/git", "bin/sh", "usr/bin/tool.so.txt"])
def test_an_extra_program_is_refused(name):
    with pytest.raises(ValueError, match="unreviewed program"):
        package(files() | {name: (b"program", 0o755)})


def test_unsafe_permissions_types_and_paths_are_refused():
    for mode in (0o4755, 0o777, 0o600):
        with pytest.raises(ValueError, match="permission"):
            package(files() | {"usr/lib/item": (b"", mode)})
    device = tarfile.TarInfo("usr/lib/device")
    device.type = tarfile.CHRTYPE
    with pytest.raises(ValueError, match="file type"):
        package(extra=[device])
    with pytest.raises(ValueError, match="unexpected path"):
        package(files() | {"usr/../probe": (b"", 0o644)})


def test_missing_content_or_another_supervisor_is_refused():
    for name in ("inv-supervisor", "usr/local/bin/python3.12", "usr/share/saintvision/contents.json"):
        content = files()
        del content[name]
        with pytest.raises(ValueError, match="incomplete"):
            package(content)
    with pytest.raises(ValueError, match="another supervisor"):
        package(files() | {"inv-supervisor": (b"other", 0o755)})


@pytest.mark.parametrize("change", [
    dict(User="0:0"), dict(User=""), dict(Entrypoint=["/bin/sh"]), dict(Cmd=["x"]), dict(Volumes={"/data": {}}),
    dict(Env=["PYTHONPATH=/tmp"]), dict(WorkingDir="/root"), dict(ExposedPorts={"80/tcp": {}}),
    *(dict(remove=name) for name in tool.LABELS), dict(remove=tool.BASE[1]), dict(add="ai.saintvision.other"),
])
def test_other_settings_are_refused(change):
    changed = copy.deepcopy(config())
    changed["Labels"].pop(change.pop("remove", None), None)
    if name := change.pop("add", None):
        changed["Labels"][name] = "1"
    changed.update(change)
    with pytest.raises(ValueError, match="settings differ"):
        package(settings=changed)


def test_the_build_downloads_only_the_pinned_base():
    assert re.findall(r"^FROM (\S+)", DOCKERFILE, re.M) == ["python@" + config()["Labels"][tool.BASE[1]], "scratch"]
    collector = (ROOT / "deploy/workload/collect_runtime.py").read_text("utf-8")
    assert not re.search(r"apt(-get)?\b|pip install|curl|https?://", DOCKERFILE + collector)
    workflow = (ROOT / ".github/workflows/reviewed-workload-image.yml").read_text("utf-8")
    assert "docker build --no-cache --network=none" in workflow


def test_the_labels_are_those_the_node_requires():
    source = (ROOT / "services/node-agent/runtime/checkpoint.go").read_text("utf-8")
    required = dict(re.findall(r'labels\["([^"]+)"\] == "([^"]+)"', source))
    assert len(required) == 4 and required.items() <= config()["Labels"].items()
