from itertools import permutations
from pathlib import Path
import re

import pytest

from settings_mounts import ROOT, WANTED, configured, same, settings, volumes

API, WORKER, OBSERVER = WANTED
NAMES = configured("secret-a", "secret-w")


def spec(name, names=None, **change):
    rows = [dict(Type="volume", Name=v, Source="/x/"+v, Destination=k, RW=False) for k, v in (names or NAMES[name]).items()]
    rows[0].update(change)
    return dict(Mounts=[dict(Type="bind", Source="/o", Destination="/var/lib/saintvision/objects", RW=True), *rows])


@pytest.mark.parametrize("name", WANTED)
def test_any_order_is_the_same(name, capsys):
    before = volumes(name, spec(name))
    for rows in permutations(spec(name)["Mounts"]):
        same(name, before, dict(Mounts=list(rows)))
    assert "DIFFERENT" not in capsys.readouterr().out


def test_the_old_comparison_depends_on_the_order():
    first = lambda s: next(m["Name"] for m in s["Mounts"] if m["Destination"].startswith(ROOT))
    one = spec(WORKER)
    assert first(one) != first(dict(Mounts=one["Mounts"][::-1]))


@pytest.mark.parametrize("name,path", [(n, p) for n, paths in WANTED.items() for p in paths])
def test_one_changed_volume_is_named_by_its_path_only(name, path, capsys):
    with pytest.raises(AssertionError, match="volume changed") as error:
        same(name, NAMES[name], spec(name, {**NAMES[name], path: "secret-other"}))
    out = capsys.readouterr().out
    assert f"SETTINGS_MOUNT {name} {path} DIFFERENT, now another volume\n" in out and out.count("DIFFERENT") == 1
    assert "secret" not in out + str(error.value)


def test_swapped_volumes_are_found(capsys):
    a, b = NAMES[WORKER]
    with pytest.raises(AssertionError, match="volume changed"):
        same(WORKER, NAMES[WORKER], spec(WORKER, {a: NAMES[WORKER][b], b: NAMES[WORKER][a]}))
    assert capsys.readouterr().out.count("DIFFERENT, now that of") == 2


def test_missing_more_or_writable_mounts_are_refused():
    for names in ({ROOT: "secret-a"}, {**NAMES[WORKER], ROOT+"-more": "secret-m"}):
        with pytest.raises(AssertionError, match="unexpected configuration mounts"):
            settings(WORKER, spec(WORKER, names))
    for change in (dict(RW=True), dict(Type="bind")):
        with pytest.raises(AssertionError, match="read-only volume"):
            settings(WORKER, spec(WORKER, **change))


def test_the_paths_are_those_of_the_compose_file():
    text = (Path(__file__).parents[1]/"docker-compose.prod.yml").read_text("utf-8")
    for name, paths in WANTED.items():
        part, = re.findall(rf"(?ms)^  {name.removeprefix('saintvision-')}:\n(.*?)(?=^  \w|^\w|\Z)", text)
        assert tuple(re.findall(rf"target: ({ROOT}\S*)", part)) == paths
