"""Paste NB-04 and NB-01 inside the existing failed-upgrade rehearsal, with the real release tools."""
import json
import os
from pathlib import Path
import subprocess
import sys

UPLOAD = Path("/etc/saintvision/upload")
CANDIDATE, PYTHON = Path("/opt/field/candidate"), "/opt/saintvision/venv/bin/python"
DATA = ("saintvision-postgres", "saintvision-minio")
NAMES = ("INV_RELEASE_COMPOSE_PROJECT INV_POSTGRES_VOLUME INV_MINIO_VOLUME INV_CONFIG_VOLUME "
         "INV_WORKER_CONFIG_VOLUME INV_MINIO_IMAGE INV_POSTGRES_IMAGE_ID INV_BUSINESS_DSN INV_RUNTIME_DSN "
         "INV_RECOVERY_EPOCH SAINTVISION_DEV_CERT_DIR INV_WEB_AUTH_CONFIG POSTGRES_PASSWORD MINIO_ROOT_USER "
         "MINIO_ROOT_PASSWORD").split()
KEEP = ",".join(["PATH", "PRIVATE", "PRODUCT", "INV_RELEASE_BACKUP_RECEIPT", *NAMES])


def overlay():
    """Two calls of the rehearsal run the blocks instead. Only test files of this disposable checkout change."""
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    call = f'sudo --preserve-env={KEEP} {PYTHON} -B "$FIELD/release.py"'
    for path, old, new in (
        ("tests/failed_upgrade.sh", "step inspect-candidate inspect_candidate\n",
         f"step inspect-candidate inspect_candidate\nstep recover-data {call} recover\n"),
        ("tests/failed_upgrade.sh", 'step rollback legacy "$INV_RELEASE_BACKUP_RECEIPT" "postgres minio"\n',
         f"step rollback {call} rollback\n"),
        ("tests/failed_upgrade.py", '    run("bash", "tests/failed_upgrade.sh")\n',
         '    run("bash", "tests/failed_upgrade.sh")\n    return\n')):
        text = Path(path).read_text(encoding="utf-8")
        assert text.count(old) == 1, old
        Path(path).write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def inspect(field, *containers):
    return subprocess.check_output(["docker", "inspect", "-f", field, *containers], text=True).split()


def private_file(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        out.write(text)
    return path


def environment(name, **changes):
    values = {n: os.environ[n] for n in NAMES} | changes
    return private_file(UPLOAD / name, "".join(f"{k}={v}\n" for k, v in values.items()) + "INV_UPLOAD_TLS=0\n")


def terminal():
    from terminal import Terminal, block
    work = Path("/root/field-private")
    work.mkdir(mode=0o700, exist_ok=True)
    t = Terminal("/root", hide=(os.environ["POSTGRES_PASSWORD"], os.environ["MINIO_ROOT_PASSWORD"]))
    t.helper("T0")
    code, out, _ = t.paste(block("T1", {"후보 저장소 폴더": CANDIDATE, "최종 승인 SHA 40자": os.environ["PRODUCT"],
                                       "비공개 작업 폴더": work}))
    assert code == 0 and "중단" not in out, out
    return t


def refused(t, name, label, values, *words, code=None):
    from terminal import block, note
    got, out, _ = t.paste(block(name, values), limit=240)
    good = got != 0 and (code is None or got == code) and all(w in out for w in words) and not t.closed
    note("ok  " if good else "FAIL", name, label, f"exit={got}")
    if not good:
        note(out[-1500:])
        raise AssertionError(label)


def without_python(t, name, values, state):
    """The permanent Python is missing. Neither the same shell nor a new one may go on with another Python."""
    from terminal import block, note
    python, away = Path(PYTHON), Path(PYTHON + ".away")
    work, before = {"후보 저장소 폴더": CANDIDATE, "최종 승인 SHA 40자": os.environ["PRODUCT"],
                    "비공개 작업 폴더": Path("/root/field-private")}, state()
    python.rename(away)
    try:
        _, out, _ = t.paste('PATH="${PYTHON_BIN%/*}:$PATH" command -v python')
        note("info", name, "another python on the path:", "yes" if out else "no")
        refused(t, name, "Python gone after NB-T1", values, "python이 PYTHON_BIN과 다릅니다", code=2)
        assert state() == before
        code, out, _ = t.paste(block("T1", work))
        assert "PYTHON_BIN 값을 고쳐 다시 붙이세요" in out and "APPROVED_SHA=" in out, out
        note("ok  ", "NB-T1 without the permanent Python", f"exit={code}")
        refused(t, name, "Python gone before NB-T1", values, "PYTHON_BIN")
        assert state() == before
    finally:
        away.rename(python)
    code, out, _ = t.paste(block("T1", work))
    assert code == 0 and "중단" not in out and "PYTHON_BIN=" + PYTHON in out, out


def recover():
    from terminal import block, expect, note
    receipt = Path(os.environ["INV_RELEASE_BACKUP_RECEIPT"])
    env, image = environment("candidate-01b1.env"), inspect("{{.Image}}", DATA[0])[0]
    other = json.loads(receipt.read_text())
    other = private_file(receipt.with_name("other-sha.json"), json.dumps(dict(other, sourceSha="0" * 40)))
    broken = private_file(UPLOAD / "broken.env", env.read_text() + "no-such-command-here\n")
    changed = private_file(UPLOAD / "changed.env", env.read_text() + "IMAGE=other\n")
    before = inspect("{{.Id}}", *DATA)
    subprocess.run(["docker", "stop", *DATA], check=True, capture_output=True)

    def values(e=env, r=receipt, i=image):
        return {"지금 쓰는 후보 환경 파일": e, "마지막 정상 영수증": r,
                "sha256:으로 시작하는 기록한 PostgreSQL 이미지 ID": i}
    with terminal() as t:
        for label, v, words, code in (
                ("image name instead of the number", values(i="postgres:16"), ["64자리여야 합니다"], 2),
                ("another image number", values(i="sha256:" + "0" * 64), ["PC3 refused"], None),
                ("receipt of another commit", values(r=other), ["PC3 refused"], None),
                ("unreadable environment file", values(e=broken), ["환경 파일을 읽지 못했습니다"], None),
                ("environment file that changes the image", values(e=changed), ["환경 파일을 읽지 못했습니다"], None)):
            refused(t, "NB-04", label, v, *words, code=code)
            assert inspect("{{.State.Running}}", *DATA) == ["false", "false"], label
        without_python(t, "NB-04", values(), lambda: inspect("{{.Id}} {{.State.StartedAt}} {{.State.Running}}", *DATA))
        code, out, _ = t.paste(block("NB-04", values()))
        assert "Started 2 existing data containers" in out, out[-1500:]
        note("info NB-04 first paste", f"exit={code}", "ready at once" if code == 0 else "stopped at the readiness check")
        for _ in range(20):
            if code == 0:
                break
            subprocess.run(["sleep", "2"], check=True)
            code, _, _ = t.paste("docker exec saintvision-postgres pg_isready -U postgres -d saintvision"
                                 " && curl -fsS http://127.0.0.1:9000/minio/health/live")
        expect("NB-04 again when both run", t.paste(block("NB-04", values())), 0,
               "Started 0 existing data containers", "accepting connections", asked=0)
    assert inspect("{{.Id}}", *DATA) == before and inspect("{{.State.Running}}", *DATA) == ["true", "true"]
    note("recover PASS")


def rollback():
    from terminal import block, expect, note
    private = Path(os.environ["PRIVATE"])
    environment("previous.env", INV_CONFIG_VOLUME="prior_api", INV_WORKER_CONFIG_VOLUME="prior_worker")
    receipt, manifest = Path(os.environ["INV_RELEASE_BACKUP_RECEIPT"]), private / "previous.json"

    def values(r=receipt, m=manifest, recreate="postgres minio"):
        return {"3-2번에서 정한 유효한 영수증": r, "이전 4서비스 manifest": m,
                "none, postgres, minio, postgres minio 중 하나": recreate}
    before = inspect("{{.Id}}", *DATA)
    with terminal() as t:
        for label, v, words in (
                ("a list outside the four", values(recreate="minio postgres"), ["허용한 네 가지가 아닙니다"]),
                ("a shorter list", values(recreate="postgres"), ["재생성 목록 불일치"]),
                ("no recreation", values(recreate="none"), ["재생성 목록 불일치"]),
                ("five-service list", values(m=private / "candidate.json"), ["must pin every PC3 service"]),
                ("receipt older than the data services", values(r=private / "stale.json"), ["PC3 refused"])):
            refused(t, "NB-01", label, v, *words, code=2)
            assert inspect("{{.Id}}", *DATA) == before, label
        everything = subprocess.check_output(["docker", "ps", "-aq"], text=True).split()
        without_python(t, "NB-01", values(), lambda: (
            subprocess.check_output(["docker", "ps", "-aq"], text=True).split(),
            inspect("{{.Id}} {{.State.StartedAt}} {{.State.Running}}", *everything)))
        out = expect("NB-01", t.paste(block("NB-01", values()), limit=420), 0, "INV_RECREATE_DATA='postgres minio'",
                     asked=0)
        lines = [line for line in out.splitlines() if line.strip() and "종료 코드" not in line]
        assert lines[-1] == "01b-1 되돌리기 4번 복귀 완료", lines[-3:]
    assert not set(before) & set(inspect("{{.Id}}", *DATA))
    wanted = {n: s["imageId"] for n, s in json.loads(manifest.read_text())["services"].items()}
    for name, number in wanted.items():
        assert inspect("{{.State.Running}} {{.Image}}", "saintvision-" + name) == ["true", number], name
    assert inspect("{{.State.Running}}", "saintvision-observer") == ["false"]
    note("rollback PASS")


if __name__ == "__main__":
    {"overlay": overlay, "recover": recover, "rollback": rollback}[sys.argv[1]]()
