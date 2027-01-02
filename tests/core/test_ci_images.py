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
        fetched = next(i for i, run in enumerate(commands) if "ci_images.py" in run and "nginx:1.30.9-alpine" in run)
        assert fetched < next(i for i, run in enumerate(commands) if suite in run)


@pytest.mark.parametrize("failure", [None, "wrong digest", "both blocked"])
def test_buildkit_lane_uses_the_verified_image_for_run_and_inspection(fake, monkeypatch, capsys, failure):
    import shlex
    import sys

    root = Path(__file__).resolve().parents[2]
    lane = (root / "tools/run_buildkit_rootless_lane.sh").read_text()
    job = yaml.safe_load((root / ".github/workflows/s08-buildkit-reference.yml").read_text())["jobs"]["rootless-roundtrip"]
    pin = job["env"]["BUILDKIT_ROOTLESS_IMAGE"]
    hub, mirror = ci.references(pin)
    calls, failures, image = fake
    failures.extend(["Request blocked"] * 3)
    image["RepoDigests"] = [mirror]

    def only_mirror(ref):
        if ref != mirror:
            raise ValueError("no canonical name")
        return image

    monkeypatch.setattr(ci, "inspect", only_mirror)
    line, = (line for line in lane.splitlines() if "tools/ci_images.py" in line)
    args = shlex.split(line.split("python3 ", 1)[1].removesuffix(")").replace("$SV_BUILDKIT_RUNTIME_IMAGE", pin))
    monkeypatch.setattr(sys, "argv", args)
    if failure:
        if failure == "wrong digest":
            image["RepoDigests"] = [mirror.split("@")[0] + "@sha256:" + "0" * 64]
            expected = "repository or digest mismatch"
        else:
            failures.append("Request blocked")
            expected = "Hub retries exhausted and Google cache unavailable"
        with pytest.raises(ValueError, match=expected):
            ci.main()
        assert not capsys.readouterr().out
        assert [cmd[-1] for cmd in calls] == [hub, hub, hub, mirror]
        return
    ci.main()
    assert capsys.readouterr().out.strip() == mirror
    assert [cmd[-1] for cmd in calls] == [hub, hub, hub, mirror]
    assert line.startswith("SV_BUILDKIT_RUNTIME_IMAGE=$(")
    assert lane.index(line) < lane.index("docker run --detach")
    assert '--runtime-image "$SV_BUILDKIT_RUNTIME_IMAGE"' in lane


@pytest.mark.parametrize("path", ["deploy/lan/Dockerfile.node", "deploy/lan/Dockerfile.node.transition-remote",
                                  "deploy/workload/Dockerfile", "deploy/intranet/portal/Dockerfile"])
def test_ci_mirror_only_substitutes_matching_pinned_bases(path, fake, tmp_path, monkeypatch):
    import re

    text = (Path(__file__).resolve().parents[2] / path).read_text()
    output = tmp_path / "env"
    monkeypatch.setenv("GITHUB_ENV", str(output))
    expected = text
    pins = re.findall(r"^FROM (\S+@sha256:\S+)", text, re.M)
    assert pins
    for pin in pins:
        key = pin.split(":")[0].split("@")[0] + "@" + pin.split("@")[1]
        if pin.startswith("nginx:"):
            key = "nginx:1.30.9-alpine"
        _, mirror = ci.references(key)
        assert mirror.split("@")[1] == pin.split("@")[1]
        fake[1].extend(["Request blocked"] * 3)
        fake[2]["RepoDigests"] = [mirror]
        ci.github_images([key])
        expected = expected.replace("FROM " + pin, "FROM " + mirror)
    env = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert ci.render_recipe(text, env) == expected
    assert ci.render_recipe(text, {}) == text
    for name, value in env.items():
        for wrong in (value[:-1] + ("0" if value[-1] != "0" else "1"), "other/" + value, "latest"):
            with pytest.raises(ValueError, match="wrong repository or digest"):
                ci.render_recipe(text, env | {name: wrong})


def test_minio_audit_uses_only_its_own_pin_in_ci(fake, monkeypatch, tmp_path):
    import runpy

    audit = Path(__file__).resolve().parents[2] / "tools/attest_part_writer.py"
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    pin = runpy.run_path(str(audit))["IMAGE"]
    _, mirror = ci.references(pin)
    fake[1].extend(["Request blocked"] * 3)
    fake[2]["RepoDigests"] = [mirror]
    output = tmp_path / "env"
    monkeypatch.setenv("GITHUB_ENV", str(output))
    ci.github_images([pin])
    assert output.read_text() == f"MINIO_IMAGE={mirror}\n"
    monkeypatch.setenv("MINIO_IMAGE", mirror)
    assert runpy.run_path(str(audit))["IMAGE"] == pin
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert runpy.run_path(str(audit))["IMAGE"] == mirror
    monkeypatch.setenv("MINIO_IMAGE", mirror.split("@")[0] + "@sha256:" + "0" * 64)
    assert runpy.run_path(str(audit))["IMAGE"] == pin


def test_pinned_workflow_inputs_pass_the_verified_reference_to_consumers():
    import shlex

    root = Path(__file__).resolve().parents[2]
    for path in (root / ".github/workflows").glob("*.yml"):
        if "ci_images.py" not in path.read_text(encoding="utf-8"):
            continue
        for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values():
            produced = set()
            for step in job.get("steps", []):
                command = step.get("run", "")
                for line in command.splitlines():
                    if "tools/ci_images.py" not in line:
                        continue
                    args = shlex.split(line.split("ci_images.py", 1)[1].lstrip('"').rstrip(")"))
                    if "--render" in args:
                        dockerfile = root / args[1]
                        for base in dockerfile.read_text(encoding="utf-8").splitlines():
                            if base.startswith("FROM ") and "@sha256:" in base:
                                assert base.split()[1].split("@")[0].split(":")[0] in produced, path
                    elif "--ref" not in args:
                        for token in args:
                            if token.startswith("--"):
                                continue
                            key = job.get("env", {}).get(token.lstrip("$"), token)
                            if key not in ci.PINS:
                                assert "--github-env" in args, (path, token)
                            if "--github-env" in args:
                                produced.add(ci.references(key)[0].split("@")[0])


def test_portal_and_web_use_the_upload_gateway_nginx_digest():
    root = Path(__file__).resolve().parents[2]
    key = "nginx:1.30.9-alpine"
    digest = ci.PINS[key]
    workflow = (root / ".github/workflows/lane-only-tests.yml").read_text(encoding="utf-8")
    assert f"INV_UPLOAD_PROXY_IMAGE: nginx@sha256:{digest}" in workflow
    for path in ("apps/web/Dockerfile", "deploy/intranet/portal/Dockerfile",
                 ".github/workflows/desktop-browser.yml"):
        lines = (root / path).read_text(encoding="utf-8").splitlines()
        assert [line.split()[1] for line in lines if line.strip().startswith("FROM nginx:")] == [
            f"{key}@sha256:{digest}"
        ]
