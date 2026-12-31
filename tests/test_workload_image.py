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
                Env=[tool.PATH])


PYTHON, LIBC, CONTENTS = "usr/local/bin/python3.12", "usr/lib/x86_64-linux-gnu/libc.so.6", tool.CONTENTS


def files(python=b"python", record=()):
    loadable = {PYTHON: hashlib.sha256(python).hexdigest(), LIBC: hashlib.sha256(b"libc").hexdigest(), **dict(record)}
    return {"inv-supervisor": (SUPERVISOR, 0o755), PYTHON: (python, 0o755), LIBC: (b"libc", 0o755),
            CONTENTS: (json.dumps({"loadable": loadable}).encode(), 0o644)}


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
    for name, (kind, _, link) in tool.ADDED.items():
        entry = tarfile.TarInfo(name)
        entry.type, entry.mode, entry.linkname = kind, 0o755, link
        places.append(entry)
    first, evidence = package()
    second, again = package(time=99999, owner=1000, reverse=True, extra=places)
    assert first == second and evidence == again
    changed, other = package(files(python=b"other"))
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


@pytest.mark.parametrize("name", ["probe", "usr/bin/git", "bin/sh", "usr/bin/tool.so.txt", "usr/lib/extra.so"])
def test_an_extra_program_is_refused(name):
    with pytest.raises(ValueError, match="unreviewed program"):
        package(files() | {name: (b"program", 0o755)})


def test_programs_and_libraries_must_match_what_the_collector_recorded():
    with pytest.raises(ValueError, match="unreviewed program recorded"):
        package(files(record={"usr/bin/git": hashlib.sha256(b"git").hexdigest()})
                | {"usr/bin/git": (b"git", 0o755)})
    with pytest.raises(ValueError, match="unreviewed program in"):
        package(files(record={"usr/lib/absent.so": "0" * 64}))
    with pytest.raises(ValueError, match="unreviewed program in"):
        package(files() | {"usr/lib/data.so.1": (b"library", 0o644)})
    for name in (PYTHON, LIBC):
        with pytest.raises(ValueError, match="differs from its record"):
            package(files() | {name: (b"changed", 0o755)})
    for name in ("inv-supervisor", PYTHON, LIBC):
        with pytest.raises(ValueError):
            package(files() | {name: (files()[name][0], 0o644)})


@pytest.mark.parametrize("name", tool.ADDED)
def test_a_place_docker_adds_must_be_empty_and_of_its_own_kind(name):
    kind, _, link = tool.ADDED[name]
    for change in (dict(type=tarfile.SYMTYPE, linkname="/usr"),
                   dict(type=tarfile.REGTYPE if kind == tarfile.DIRTYPE else tarfile.DIRTYPE)):
        entry = tarfile.TarInfo(name)
        entry.type, entry.mode, entry.linkname = kind, 0o755, link
        for key, value in change.items():
            setattr(entry, key, value)
        with pytest.raises(ValueError, match="place Docker adds"):
            package(extra=[entry])
    if kind == tarfile.REGTYPE:
        with pytest.raises(ValueError, match="place Docker adds"):
            package(files() | {name: (b"content", 0o644)})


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
    dict(Env=["PYTHONPATH=/tmp"]), dict(Env=["PATH=/tmp"]), dict(Env=[]),
    dict(Env=[tool.PATH, "PYTHONPATH=/tmp"]), *(dict(replace=name) for name in tool.LABELS | tool.BASE), dict(WorkingDir="/root"), dict(ExposedPorts={"80/tcp": {}}),
    *(dict(remove=name) for name in tool.LABELS), *(dict(remove=name) for name in tool.BASE), dict(add="ai.saintvision.other"),
])
def test_other_settings_are_refused(change):
    changed = copy.deepcopy(config())
    changed["Labels"].pop(change.pop("remove", None), None)
    if name := change.pop("add", None):
        changed["Labels"][name] = "1"
    if name := change.pop("replace", None):
        changed["Labels"][name] = "sha256:" + "0" * 64
    changed.update(change)
    with pytest.raises(ValueError, match="settings differ"):
        package(settings=changed)


def test_the_build_downloads_only_the_pinned_base():
    name, pinned = tool.BASE.values()
    assert re.findall(r"^FROM (\S+)", DOCKERFILE, re.M) == ["python@" + pinned, "scratch"]
    assert config()["Labels"] == tool.LABELS | tool.BASE and name.startswith("docker.io/library/python:3.12-")
    assert re.findall(r"^ENV (\S+)$", DOCKERFILE, re.M) == [tool.PATH]
    collector = (ROOT / "deploy/workload/collect_runtime.py").read_text("utf-8")
    assert not re.search(r"apt(-get)?\b|pip install|curl|https?://", DOCKERFILE + collector)
    workflow = (ROOT / ".github/workflows/reviewed-workload-image.yml").read_text("utf-8")
    assert "docker build --no-cache --network=none" in workflow


def test_the_labels_are_those_the_node_requires():
    source = (ROOT / "services/node-agent/runtime/checkpoint.go").read_text("utf-8")
    required = dict(re.findall(r'labels\["([^"]+)"\] == "([^"]+)"', source))
    assert len(required) == 4 and required.items() <= config()["Labels"].items()
