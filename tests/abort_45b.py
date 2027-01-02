"""NB-41 and NB-45b, unchanged, for a real abort. The product's own journey made everything here. Only the note tool is counted, not run."""
import json, os, re, shutil, subprocess, sys
from pathlib import Path
from node_transition_approval import digest
here = Path(__file__).resolve().parent / "abort45b"; log = Path("/var/tmp/sv-abort-45b")
tool = Path("/opt/saintvision/repo/fieldtrial/departure_note.py")


def say(*words):
    with log.open("a") as out: print(*words, file=out)


def paste(name, lines, python, **fill):
    body = (here / (name + ".bash")).read_text("utf-8")
    for old, new in fill.values():
        assert body.count(old) == 1, old; body = body.replace(old, new)
    assert "'<" not in body
    script = here / (name + ".paste"); script.write_text((here / "NB-T0.bash").read_text("utf-8") + "\n" + lines + "\nexport PYTHON_BIN=" + str(python) + "\n" + body)
    done = subprocess.run(["script", "-qefc", f"bash {script}", "/dev/null"], stdin=subprocess.DEVNULL, capture_output=True, timeout=180, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    return done.returncode, done.stdout.decode("utf-8", "replace").replace("\r", "")


def apply(cycle, folder, registry, previous, proofs, confirm):
    base = Path("/root/abort45b"); base.mkdir(mode=0o700); calls = base / "calls"; python = base / "python"
    assert not tool.exists(); tool.parent.mkdir(parents=True); shutil.copyfile(here / "departure_note.py", tool)
    python.write_text(f"""#!/bin/bash
case " $* " in *" {tool} "*) echo called >> {calls}; echo "DEPARTURE_NOTED stand-in"; exit 0;; esac
exec {sys.executable} "$@"
"""); python.chmod(0o755)
    values = f"export STATE={cycle.state} BUNDLE={cycle.bundle} NORMAL={cycle.pilot.parents[1]} DIR={folder} REG={registry}; LIVE=(--revocations {registry})"  # this journey has no installation login; the word is only given twice
    journal = cycle.state / "leaf-rotation-batch.json"; given_up = journal.read_bytes(); assert json.loads(given_up)["phase"] == "prepared"
    code, out = paste("NB-41", values, python, dir=("'<이탈 작업 폴더. 아래 표에서 고른 절대 경로>'", str(folder)))
    say("NB41", [l.split(" ")[:-1] for l in out.splitlines() if "DEPARTURE_FOLDER_OK" in l]); assert "DEPARTURE_FOLDER_OK 마감 전 갱신, 하던 이탈의 폴더" in out, out[-900:]
    code, out = paste("NB-45b", values, python, extra=("'<NB-45a와 같게>'", f"--previous-archive {previous} --peer-floor-observations {proofs}"), confirm=("'<NB-45a가 준 confirm>'", confirm))
    say("NB45B_ABORT exit", code, "aborted", "DEPARTURE_ABORTED" in out, "note calls", len(calls.read_text().split()) if calls.exists() else 0)
    if code: say(out[-1500:])
    assert code == 0 and "DEPARTURE_ABORTED" in out and "종료 코드 0" in out and not calls.exists() and "DEPARTURE_NOTED" not in out
    outcome, = [json.loads(l) for l in out.splitlines() if l.startswith("{")]
    # what the block read is what the product left: the journal before, its bundle and its archive
    now = json.loads(journal.read_bytes()); bundle = Path(now["bundlePath"]); raw = (bundle / "batch.json").read_bytes()
    assert now["phase"] == "finalized" and bundle != cycle.bundle and digest(raw) == now["batchDigest"] and journal.read_bytes() == json.loads(previous.read_bytes())["terminalJournalRaw"].encode()
    assert previous == cycle.state / "leaf-rotation-finalized" / (json.loads(raw)["batchId"] + ".json")
    say("NB45B_ABORT restored bundlePath, batch.json and archive are the predecessor's")
    # the same check on copies of the real files, each with one thing wrong
    check = re.search(r"<<'PY'\n(.*?)\nPY\n", (here / "NB-45b.bash").read_text("utf-8"), re.S)[1]
    end = cycle.state / "leaf-rotation-finalized" / (json.loads((cycle.bundle / "batch.json").read_bytes())["batchId"] + ".json")
    def run(label, good, **change):
        copy = base / label.replace(" ", "-"); (copy / "leaf-rotation-finalized").mkdir(parents=True)
        files = {"leaf-rotation-batch.json": journal.read_bytes(), "control-cert.pem": (cycle.state / "control-cert.pem").read_bytes(), "leaf-rotation-finalized/" + end.name: end.read_bytes(), "leaf-rotation-finalized/" + previous.name: previous.read_bytes()}
        for name, data in {**files, **change.get("files", {})}.items(): (copy / name).write_bytes(data)
        done = subprocess.run([sys.executable, "-I", "-B", "-", folder / "approval.json", copy, cycle.bundle], input=check.encode(), capture_output=True, timeout=60)
        say("NB45B_COPY", label, "exit", done.returncode, done.stdout.decode().strip()); assert (done.returncode == 0 and done.stdout == b"abort\n") is good, done.stderr[-500:]
    run("as left", True); run("journal not put back", False, files={"leaf-rotation-batch.json": given_up})
    run("closing changed", False, files={"leaf-rotation-finalized/" + end.name: end.read_bytes().replace(b"revoked-abort:1", b"revoked-abort:2")})
    run("closing of the renewal before", False, files={"leaf-rotation-finalized/" + end.name: previous.read_bytes()})
    say("NB45B_ABORT_DONE"); return outcome
