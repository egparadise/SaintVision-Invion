import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
import yaml

from tools.core_shards import COUNT, assign, combine, identity


def test_body_setup_and_join_are_independent():
    jobs = yaml.safe_load(Path(".github/workflows/core.yml").read_text("utf8"))["jobs"]
    body = jobs["core-body"]
    assert body["strategy"]["matrix"]["shard"] == list(range(COUNT))
    assert not body["strategy"]["fail-fast"]
    assert "needs" not in body and "needs" not in jobs["core"]
    assert body["timeout-minutes"] == jobs["core"]["timeout-minutes"] == 45
    for name in ("Create disposable CX01 PostgreSQL", "Start digest-pinned product ObjectStore service",
                 "Build Node and isolated synthetic workload image", "Build pinned Python workload image for kernel integration",
                 "Build production API image and require explicit configuration", "Cleanup disposable CX01 PostgreSQL"):
        step, = [s for s in jobs["core"]["steps"] if s.get("name") == name]
        assert body["steps"].count(step) == 1
    assert any("--core-shard=" in s.get("run", "") for s in body["steps"])
    assert any("tools/core_shards.py" in s.get("run", "") for s in jobs["core-evidence"]["steps"])


@pytest.mark.parametrize("mutation", ["ok", "duplicate", "missing", "collection", "wrong shard", "absent", "collision"])
def test_exact_collection_join(tmp_path, mutation):
    ids = [f"tests/test_new_{i}.py::Example::test_case[x.{n}]" for i in range(12) for n in range(2)]
    plan = assign(ids)
    assert plan[::2] == plan[1::2]
    for i in range(COUNT):
        path = tmp_path / f"core-body-{i}"
        if i == 0 and mutation == "absent":
            continue
        path.mkdir()
        (path / "collection.json").write_text(json.dumps(ids[1:] if i == 0 and mutation == "collection" else ids))
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", time="1")
        for node, owner in zip(ids, plan, strict=True):
            if owner == i:
                cls, name = identity(node)
                ET.SubElement(suite, "testcase", classname=cls, name=name, time="0.1")
        if i == 0:
            if mutation == "duplicate":
                suite.append(suite[0])
            elif mutation == "missing":
                suite.remove(suite[0])
            elif mutation == "wrong shard":
                suite[0].set("classname", "other")
        if mutation == "collision":
            (path / "result.json").write_text("{}")
        ET.ElementTree(root).write(path / "core-tests.xml")
    if mutation != "ok":
        with pytest.raises(ValueError):
            combine(tmp_path, tmp_path)
        return
    combine(tmp_path, tmp_path)
    cases = ET.parse(tmp_path / "core-tests.xml").findall(".//testcase")
    assert [(c.get("classname"), c.get("name")) for c in cases] == list(map(identity, ids))


@pytest.mark.parametrize("value, stable", [("'fixed'", True), ("str(uuid4())", False),
                                           ("pytest.param(str(uuid4()), id='other')", True), ("*{'a', 'b', 'c', 'd', 'e', 'f'}", False)])
def test_a_name_that_changes_stops_the_collection(tmp_path, value, stable):
    (tmp_path / "dist").mkdir()
    (tmp_path / "test_sample.py").write_text(
        f"import pytest\nfrom uuid import uuid4\ndef body(v): pass\ntest_one = pytest.mark.parametrize('v', [{value}])(body)\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    env = {**os.environ, "PYTHONPATH": str(Path.cwd()), "PYTHONHASHSEED": "7"}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tools.core_shards", "--core-shard=0"],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert (done.returncode == 0) is stable, done.stdout + done.stderr
    assert (tmp_path / "dist/collection.json").is_file() is stable
    said = "First difference at " if value.startswith("*") else "a fixed id: test_sample.py::test_one["
    assert stable or said in done.stdout + done.stderr


def test_a_second_collection_that_fails_after_writing_its_list_is_refused(tmp_path):
    (tmp_path / "dist").mkdir()
    (tmp_path / "test_sample.py").write_text("def test_one(): pass\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(
        "import os\ndef pytest_sessionfinish(session):\n"
        "    if target := os.environ.get('CORE_SECOND_COLLECTION'):\n"
        "        assert os.path.isfile(target)\n        session.exitstatus = 3\n")
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tools.core_shards", "--core-shard=0"],
                          cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(Path.cwd())}, capture_output=True, text=True, timeout=60)
    assert done.returncode and "the second collection failed with exit code 3" in done.stdout + done.stderr
    assert not list((tmp_path / "dist").iterdir())
