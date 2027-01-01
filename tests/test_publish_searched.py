"""Nothing of the real login journey is printed or uploaded before all of it was searched for its secrets.

The steps are the ones of the workflow file. They run here with a small test in place of the journey.
"""
import base64
import hashlib
import html
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import quote

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/browser_checks/publish_searched.py"
VALUE = "Zq7+/=&<'\"pass-word-0123456789abcdef"
CODE = "k3J9_opaque-login-code-77421"
OUT = ".work/next-core-resume-journey"


def whole(*values):
    """The list as the login test leaves it, with its closing line."""
    lines = b"".join(json.dumps(value).encode() + b"\n" for value in values)
    return lines + json.dumps({"values": len(values), "sha256": hashlib.sha256(lines).hexdigest()}).encode() + b"\n"


def cut(content, *numbers):
    return b"".join(line for number, line in enumerate(content.splitlines(keepends=True)) if number not in numbers)


def steps():
    workflow = yaml.safe_load((ROOT / ".github/workflows/next-core-resume-journey.yml").read_text(encoding="utf-8"))
    return workflow["jobs"]["screen-journeys"]["steps"]


def one(name):
    step, = [step for step in steps() if step.get("name", "").startswith(name)]
    return step


@pytest.fixture
def search(tmp_path):
    folder, values = tmp_path / "wanted", tmp_path / "values"
    folder.mkdir()
    values.write_bytes(whole(VALUE, CODE))
    (folder / "journey.xml").write_text("<testsuite/>")
    (folder / "journey-report.json").write_text('{"status": "PASS", "people": 5}')

    def run(keep=True):
        done = subprocess.run([sys.executable, TOOL, folder, values, tmp_path / "searched"], capture_output=True, text=True, check=False)
        said = done.stdout + done.stderr
        assert VALUE not in said and CODE not in said and "opaque" not in said
        assert (tmp_path / "searched").exists() == (done.returncode == 0)
        return done.returncode, said
    run.folder, run.values, run.out = folder, values, tmp_path / "searched"
    return run


def test_clean_files_are_copied_as_they_were_searched(search):
    (search.folder / "more").mkdir()
    (search.folder / "more/notes.txt").write_text("nothing")
    assert search() == (0, "searched 3 files, nothing found\n")
    for path in search.folder.rglob("*.*"):
        assert (search.out / path.relative_to(search.folder)).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("text", [
    VALUE, CODE, quote(VALUE, safe=""), html.escape(VALUE), json.dumps(VALUE), VALUE[3:22], CODE[:16],
    *(base64.b64encode(f"{name}:{VALUE}:x".encode()).decode() for name in ("a", "ab", "abc")),
    "eyJhbGciOiJSUzI1NiJ9.e30.c2ln", "-----BEGIN PRIVATE KEY-----", "https://portal.test/callback?state=x&code=1f0c9a77-aaaa-bbbb",
])
@pytest.mark.parametrize("name", ["journey.xml", "journey-output.txt"])
def test_a_secret_is_found_in_every_form_and_only_its_file_is_named(search, text, name):
    (search.folder / name).write_text(f"before {text} after")
    code, said = search()
    assert code == 1 and said.startswith(f"not published: {name}: holds ") and len(said.splitlines()) == 1
    assert text not in said


@pytest.mark.parametrize("change, said", [
    (lambda s: s.values.unlink(), "the search was not finished: FileNotFoundError"),
    (lambda s: s.values.write_text('"cut off in the mid'), "the search was not finished: Incomplete"),
    (lambda s: s.values.write_bytes(b""), "the search was not finished: Incomplete"),
    (lambda s: s.values.write_bytes(cut(whole(VALUE, CODE), 2)), "the search was not finished: Incomplete"),  # no closing line
    (lambda s: s.values.write_bytes(cut(whole(VALUE, CODE), 1)), "the search was not finished: Incomplete"),  # the last value is gone
    (lambda s: s.values.write_bytes(cut(whole(VALUE, CODE), 1, 2)), "the search was not finished: Incomplete"),
    (lambda s: s.values.write_bytes(whole(VALUE, CODE).replace(b"77421", b"77422")), "the search was not finished: Incomplete"),
    (lambda s: s.values.write_bytes(whole(VALUE) + whole(CODE)), "the search was not finished: Incomplete"),
    (lambda s: s.values.write_bytes(whole("short")), "the search was not finished: ValueError"),
    (lambda s: s.out.mkdir(), "the search was not finished: FileExistsError"),
    (lambda s: (s.folder / "trace.zip").write_bytes(b"PK"), "trace.zip: this kind of file cannot be searched"),
    (lambda s: (s.folder / "shot.png").write_bytes(b"x"), "shot.png: this kind of file cannot be searched"),
    (lambda s: (s.folder / f"{CODE}.txt").write_text("x"), "file number 3: its name holds a secret"),
    (lambda s: [path.unlink() for path in s.folder.iterdir()], "there is no file to search"),
])
def test_a_search_that_cannot_be_finished_publishes_nothing(search, change, said):
    change(search)
    code, text = search()
    assert code == 1 and said in text


def journey(tmp_path, body):
    """Run the workflow's own steps with this test in place of the journey: (job passed, public log, uploaded)."""
    bash = shutil.which("bash")
    assert bash, "the workflow's steps need bash"
    work, temp = tmp_path / "work", tmp_path / "temp"
    (work / OUT).mkdir(parents=True)
    temp.mkdir()
    (work / "test_small.py").write_text("import json, os, pathlib\n"
                                        "from card25_real_login import KEPT\n"
                                        "remember = KEPT.add\n"
                                        "def test_journey():\n    try:\n        journey()\n    finally:\n        KEPT.close()\n"
                                        f"def journey():\n{body}", encoding="utf-8")
    # The list is kept by the class that the real journey uses. Its module also holds what only Linux has.
    source = (ROOT / "tests/integration/card25_real_login.py").read_text(encoding="utf-8")
    (work / "card25_real_login.py").write_text("import hashlib, json, os\n" + source[source.index("class KeptValues"):source.index("class RealLogin")],
                                               encoding="utf-8")
    shutil.copytree(ROOT / "tools/browser_checks", work / "tools/browser_checks", ignore=shutil.ignore_patterns("__pycache__"))
    python = temp / "bin"
    python.mkdir()
    (python / "python").write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n', newline="\n")
    (python / "python").chmod(0o755)
    env = {**os.environ, "RUNNER_TEMP": temp.as_posix(), "PATH": f"{python}{os.pathsep}{os.environ['PATH']}", "ARTIFACT": "real-login",
           "TESTS": "test_small.py::test_journey", "INV_LOGIN_SECRET_VALUES": (temp / "login-secret-values").as_posix(),
           "FOLDER": (temp / "searched").as_posix()}

    def step(name):
        return subprocess.run([bash, "-e", "-c", one(name)["run"]], cwd=work, env=env, capture_output=True, text=True,
                              encoding="utf-8", check=False)
    ran, searched = step("Run the screen journey"), step("Search everything of the real login")
    log, uploaded = ran.stdout + ran.stderr + searched.stdout + searched.stderr, []
    if searched.returncode == 0:  # what the conditions of the two steps below say
        log += step("Print reports").stdout
        uploaded = sorted(path.name for path in (temp / "searched").iterdir())
    return ran.returncode == searched.returncode == 0, log, uploaded


LEAK = f"    remember({VALUE!r})\n"


def test_a_clean_pass_and_a_clean_failure_are_published(tmp_path):
    passed, log, uploaded = journey(tmp_path / "pass", LEAK + "    print('JOURNEY went well')\n")
    assert passed and "JOURNEY went well" in log and "1 passed in" in log
    assert uploaded == ["journey-output.txt", "journey.xml"]
    passed, log, uploaded = journey(tmp_path / "fail", "    remember(os.urandom(16).hex())\n    raise RuntimeError('step 3')\n")
    assert not passed and "RuntimeError: step 3" in log and "1 failed in" in log
    assert uploaded == ["journey-output.txt", "journey.xml"]


@pytest.mark.parametrize("body, files", [
    (f"    print({VALUE!r})\n", ["journey-output.txt"]),  # passes, and says it
    (f"    raise RuntimeError({VALUE!r})\n", ["journey-output.txt", "journey.xml"]),  # fails, and the last file says it
    (f"    pathlib.Path('{OUT}/journey-report.json').write_text(json.dumps({VALUE!r}))\n", ["journey-report.json"]),
    (f"    pathlib.Path('{OUT}/journey-report.json').write_text(json.dumps({VALUE!r})); assert False\n", ["journey-report.json"]),
])
def test_a_planted_value_stops_the_log_and_the_upload(tmp_path, body, files):
    # The value reaches the test from a file, so that a printed source line is not what is found.
    (tmp_path / "value").write_text(VALUE, encoding="utf-8")
    hidden = f"pathlib.Path({str(tmp_path / 'value')!r}).read_text()"
    passed, log, uploaded = journey(tmp_path, f"    remember({hidden})\n" + body.replace(repr(VALUE), hidden))
    assert not passed and uploaded == [] and VALUE not in log
    assert [line.split(": ")[1] for line in log.splitlines() if line.startswith("not published: ")] == files


@pytest.mark.parametrize("body", [
    "    remember('first-value-of-it'); os.remove(os.environ['INV_LOGIN_SECRET_VALUES'])\n",
    "    remember('first-value-of-it'); open(os.environ['INV_LOGIN_SECRET_VALUES'], 'w').close()\n",
    "    remember('first-value-of-it'); open(os.environ['INV_LOGIN_SECRET_VALUES'], 'w').close(); assert False\n",
    "    os._exit(3)\n",  # killed: nobody says that the list is whole
])
def test_a_run_that_lost_its_values_publishes_nothing(tmp_path, body):
    passed, log, uploaded = journey(tmp_path, body)
    assert not passed and uploaded == [] and "the search was not finished" in log


def test_the_workflow_publishes_the_login_only_after_the_search():
    names = [step.get("name", "") for step in steps()]
    last = [names.index(one(name)["name"]) for name in ("Run the screen journey", "Search everything of the real login",
                                                        "Print reports", "Upload journey")]
    assert last == list(range(len(names) - 4, len(names)))
    search_step, show, upload = (steps()[at] for at in last[1:])
    assert search_step["id"] == "searched" and search_step["if"] == "always() && (matrix.artifact == 'real-login' || matrix.single == true)"
    only = "always() && ((matrix.artifact != 'real-login' && matrix.single != true) || steps.searched.outcome == 'success')"
    folder = "${{ (matrix.artifact == 'real-login' || matrix.single == true) && format('{0}/searched', runner.temp) || '" + OUT + "' }}"
    assert show["if"] == upload["if"] == only
    assert show["env"] == {"FOLDER": folder} and upload["with"]["path"] == folder + "/"
    assert "continue-on-error" not in json.dumps(steps())
    run = one("Run the screen journey")
    assert run["env"]["INV_LOGIN_SECRET_VALUES"] == "${{ runner.temp }}/login-secret-values"
    jobs = yaml.safe_load((ROOT / ".github/workflows/next-core-resume-journey.yml").read_text(encoding="utf-8"))["jobs"]
    cases = jobs["screen-journeys"]["strategy"]["matrix"]["include"]
    assert {case["artifact"] for case in cases if case.get("single") is True} == {"single-release", "single-recent"}
    assert 'if [[ "$ARTIFACT" == real-login || "$ARTIFACT" == single-* ]]; then' in run["run"]
    assert run["run"].index("exec >") < run["run"].index("python -m pytest")
