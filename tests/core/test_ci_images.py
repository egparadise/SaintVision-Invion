"""No network or daemon needed to exercise the CI-only pull boundary."""
import subprocess
from pathlib import Path

import pytest
import yaml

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


# Reapprove the workflow and pin its service together. Do not bypass other pull checks.
SERVICE_EXCEPTIONS = {
    "ac11-security-scan.yml": "2d933a6276fed023da3e652aeb794f0976c2b19c",
}


def approved_service_exception(path):
    if path.name not in SERVICE_EXCEPTIONS:
        return False
    blob = subprocess.check_output(["git", "hash-object", "--no-filters", str(path)], text=True)
    assert blob.strip() == SERVICE_EXCEPTIONS[path.name], "AC-11 workflow must be reapproved"
    return True


def test_service_exception_rejects_modified_workflow(tmp_path):
    path = tmp_path / "ac11-security-scan.yml"
    path.write_text("image: postgres:16\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="reapproved"):
        approved_service_exception(path)


def test_services_and_explicit_hub_pulls():
    root = Path(__file__).resolve().parents[2]
    workflows = root / ".github/workflows"
    assert all((workflows / name).is_file() for name in SERVICE_EXCEPTIONS)
    for path in workflows.glob("*.yml"):
        if path.name == "desktop-browser.yml":
            continue
        exception = approved_service_exception(path)
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("image: postgres"):
                if exception and line.strip() == "image: postgres:16":
                    continue
                assert line.strip() == "image: postgres:16@sha256:" + ci.PINS["postgres:16"]
            if "docker pull " in line:
                assert path.name == "backend.yml" and '"$MLFLOW_IMAGE"' in line


def test_wrong_platform_is_not_a_download_failure(monkeypatch):
    calls = []

    def run(*args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, '[{"Os":"linux","Architecture":"arm64"}]', "")

    monkeypatch.setattr(ci, "docker", run)
    with pytest.raises(ValueError, match="platform"):
        ci.fetch("postgres:16")
    assert [c[0] for c in calls] == ["pull", "image"]


def test_pinned_minio_mirror_has_exact_namespace_and_digest(fake, monkeypatch):
    hub = "coollabsio/minio@sha256:" + "a" * 64
    mirror = "mirror.gcr.io/" + hub
    calls, failures, image = fake
    failures.extend(["Request blocked"] * 3)
    image["RepoDigests"] = [mirror]
    assert ci.fetch("docker.io/" + hub) == mirror
    assert [c[-1] for c in calls] == [hub] * 3 + [mirror]
    failures.extend(["Request blocked"] * 3)
    monkeypatch.setattr(ci, "inspect", lambda ref: image if ref == mirror else {"Id": "wrong"})
    with pytest.raises(ValueError, match="canonical"):
        ci.fetch(hub, canonical=True)


def test_digest_failure_does_not_retry(fake):
    calls, failures, _ = fake
    failures.append("digest mismatch")
    with pytest.raises(ValueError, match="digest mismatch"):
        ci.fetch("postgres:16")
    assert len(calls) == 1


def test_backend_helpers_use_the_same_image_as_the_service():
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/backend.yml"
    lines = {line.strip() for line in workflow.read_text(encoding="utf-8").splitlines()}
    for key in ("image", "INV_TEST_ROLE_GUARD_IMAGE", "INV_TEST_ARCHIVER_IMAGE"):
        assert f"{key}: postgres:16@sha256:" + ci.PINS["postgres:16"] in lines
    # Both whole-suite lanes start nginx inside tests, so it must be there before the first test.
    for name, job, suite in (("backend", "backend", "--junitxml=backend-tests.xml"),
                             ("core", "core-body", "--junitxml=dist/core-tests.xml")):
        steps = yaml.safe_load(workflow.with_name(name + ".yml").read_text(encoding="utf-8"))["jobs"][job]["steps"]
        commands = [step.get("run", "") for step in steps]
        fetched = next(i for i, run in enumerate(commands) if "ci_images.py" in run and "nginx:1.27-alpine" in run)
        assert fetched < next(i for i, run in enumerate(commands) if suite in run)
