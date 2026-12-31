"""No network or daemon needed to exercise the CI-only pull boundary."""
import subprocess
from pathlib import Path

import pytest

from tools import ci_images as ci


@pytest.fixture
def fake(monkeypatch):
    calls = []
    failures = []
    image = {"Id": "local", "Os": "linux", "Architecture": "amd64"}

    def run(*args):
        calls.append(args)
        if args[0] == "pull" and failures:
            error = failures.pop(0)
            if error == "timeout":
                raise subprocess.TimeoutExpired(args, 180)
            return subprocess.CompletedProcess(args, 1, "", error)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(ci, "docker", run)
    monkeypatch.setattr(ci, "inspect", lambda ref: image)
    monkeypatch.setattr(ci.time, "sleep", lambda delay: None)
    return calls, failures, image


@pytest.mark.parametrize("value", ["postgres:latest", "new:16", "host.io/name@sha256:" + "a"*64,
                                    "postgres@sha256:abc", "postgres", "--help"])
def test_unlocked_input_never_pulled(fake, value):
    with pytest.raises(ValueError):
        ci.fetch(value)
    assert not fake[0]


@pytest.mark.parametrize("count", range(4))
def test_only_pull_retried_and_matching_repo_not_first(fake, count, capsys):
    calls, failures, image = fake
    hub, mirror = ci.references("postgres:16")
    expected = mirror if count == 3 else hub
    failures.extend(["Request blocked", "timeout", "429"][:count])
    image["RepoDigests"] = ["unrelated@" + hub.split("@")[1], expected]
    assert ci.fetch("postgres:16") == expected
    assert calls == [("pull", "--platform", "linux/amd64", ref)
                     for ref in [hub, hub, hub, mirror][:count+1]] + [("tag", expected, "postgres:16")]
    assert f"source={expected} retries={count}" in capsys.readouterr().err


@pytest.mark.parametrize("count", [0, 3])
def test_wrong_digest_or_repository_stops_before_tag(fake, count):
    calls, failures, image = fake
    failures.extend(["429"] * count)
    image["RepoDigests"] = ["postgres@sha256:" + "0"*64, ci.references("postgres:16")[1-count//3]]
    with pytest.raises(ValueError, match="mismatch"):
        ci.fetch("postgres:16")
    assert len(calls) == count + 1 and all(c[0] == "pull" for c in calls)


def test_no_unpinned_fallback(fake):
    calls, failures, _ = fake
    failures.extend(["manifest unknown"] * 4)
    with pytest.raises(ValueError, match="exhausted"):
        ci.fetch("python:3.12-slim")
    assert len(calls) == 4


def test_services_and_explicit_hub_pulls():
    root = Path(__file__).resolve().parents[2]
    for path in (root / ".github/workflows").glob("*.yml"):
        if path.name == "desktop-browser.yml":
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("image: postgres"):
                assert line.strip() == "image: postgres:16@sha256:" + ci.PINS["postgres:16"]
            if "docker pull " in line:
                assert path.name == "backend.yml" and '"$MLFLOW_IMAGE"' in line
