"""Pytest plugin and exact four-way Core JUnit join. File weights come from
52785589287 core-tests.xml and new slow files in 52810927174's progress log.
"""
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from _pytest.junitxml import bin_xml_escape, mangle_test_address, xml_key

COUNT = 4
SECOND = "CORE_SECOND_COLLECTION"


def assign(ids):
    costs = json.loads(Path(__file__).with_name("core-file-seconds.json").read_text())
    sizes = Counter(node.split("::", 1)[0] for node in ids)
    loads = [0.0] * COUNT
    owners = {}
    weights = {path: costs.get(path, 0.5 + size * 0.05) for path, size in sizes.items()}
    for path in sorted(weights, key=lambda p: (-weights[p], p)):
        index = loads.index(min(loads))
        owners[path] = index
        loads[index] += weights[path]
    return [owners[node.split("::", 1)[0]] for node in ids]


def pytest_addoption(parser):
    parser.addoption("--core-shard", type=int, choices=range(COUNT), required=True)


def collect_again(config):
    """The names another process gives the same tests. Random parameters without a fixed id differ."""
    target = Path("dist/second-collection.json")
    target.unlink(missing_ok=True)
    arguments = [a for a in config.invocation_params.args if not str(a).startswith("--junitxml")]
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", *arguments],
                          env={**os.environ, SECOND: str(target), "PYTHONHASHSEED": "1"}, capture_output=True, text=True)
    # A list left behind by a process that then failed is not a finished collection.
    if done.returncode or not target.is_file():
        target.unlink(missing_ok=True)
        raise pytest.UsageError(f"the second collection failed with exit code {done.returncode}: {done.stdout[-800:]}{done.stderr[-800:]}")
    names = json.loads(target.read_text(encoding="utf8"))
    target.unlink()
    return names


def require_fixed_names(ids, again):
    if ids != again:
        changed = sorted(set(ids) - set(again))
        if not changed and len(ids) == len(again):
            at = next(i for i, pair in enumerate(zip(ids, again, strict=True)) if pair[0] != pair[1])
            raise pytest.UsageError(f"two collections order the same tests differently; sort the parameters. "
                                    f"First difference at {at}: {ids[at]} and {again[at]}")
        changed = changed or sorted(set(again) - set(ids)) or ["a repeated name"]
        raise pytest.UsageError(f"{len(changed)} test names differ between two collections; give the parameter a fixed id: "
                                + ", ".join(changed[:30]))


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # After pytest has applied all ordinary marker, ignore and deselect rules.
    result = yield
    index = config.getoption("--core-shard")
    ids = [item.nodeid for item in items]
    if second := os.environ.get(SECOND):
        Path(second).write_text(json.dumps(ids), encoding="utf8")
        return result
    require_fixed_names(ids, collect_again(config))
    plan = assign(ids)
    Path("dist/collection.json").write_text(json.dumps(ids), encoding="utf8")
    if report := config.stash.get(xml_key, None):
        report.add_global_property("part", str(index))  # the release verdict compares it with the artifact
    items[:] = [item for item, owner in zip(items, plan, strict=True) if owner == index]
    return result


def identity(node):
    *parts, name = mangle_test_address(node)
    return bin_xml_escape(".".join(parts)), bin_xml_escape(name)


def combine(folder, target):
    folders = [folder / f"core-body-{i}" for i in range(COUNT)]
    if set(folder.glob("core-body-*")) != set(folders):
        raise ValueError("Missing or unexpected shard")
    manifests = [json.loads((p / "collection.json").read_bytes()) for p in folders]
    ids = manifests[0]
    if not ids or any(other != ids for other in manifests):
        raise ValueError("Core collections disagree")
    keys = list(map(identity, ids))
    if len(set(keys)) != len(ids):
        raise ValueError("Duplicate collected JUnit identity")
    plan = assign(ids)
    cases = {}
    elapsed = 0.0
    for index, path in enumerate(folders):
        suite, = ET.parse(path / "core-tests.xml").getroot().findall("testsuite")
        rows = suite.findall("testcase")
        expected = [key for key, owner in zip(keys, plan, strict=True) if owner == index]
        actual = [(c.attrib["classname"], c.attrib["name"]) for c in rows]
        if not expected or Counter(actual) != Counter(expected):
            raise ValueError(f"Shard {index} JUnit mismatch: missing {Counter(expected)-Counter(actual)}, extra {Counter(actual)-Counter(expected)}")
        cases.update(zip(actual, rows, strict=True))
        elapsed += float(suite.attrib["time"])
        for src in path.iterdir():
            if src.name in {"collection.json", "core-tests.xml"}:
                continue
            dest = target / src.name
            if dest.exists():
                raise ValueError(f"Repeated evidence path {src.name}")
            if src.is_dir():
                shutil.copytree(src, dest)
            else:
                shutil.copyfile(src, dest)
    root = ET.Element("testsuites")
    merged = ET.SubElement(root, "testsuite", suite.attrib.copy())
    merged.extend(cases[key] for key in keys)
    merged.attrib.update(tests=str(len(ids)), time=f"{elapsed:.3f}")
    for tag, field in [("error", "errors"), ("failure", "failures"), ("skipped", "skipped")]:
        merged.set(field, str(len(merged.findall(f"testcase/{tag}"))))
    ET.ElementTree(root).write(target / "core-tests.xml", encoding="utf-8", xml_declaration=True)
    print(f"Core JUnit: {len(ids)} selected, {len(cases)} accounted for, 0 missing, 0 duplicate")
    for key in sorted(keys, key=lambda k: -float(cases[k].attrib["time"]))[:10]:
        print(cases[key].attrib["time"], *key)


if __name__ == "__main__":
    combine(Path(sys.argv[1]), Path("dist"))
