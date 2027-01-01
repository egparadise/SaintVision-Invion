"""Takes the place of tests/failed_upgrade.py in the disposable checkout: same fixture, field blocks pasted word for word."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

HERE, CANDIDATE = Path(os.environ.get("FIELD_BLOCKS", ".")), "/opt/field/candidate"
UPLOAD = "/etc/saintvision/upload"; ENV, DSN = UPLOAD + "/candidate-01b1.env", UPLOAD + "/inspection.dsn"
private = Path(os.environ["PRIVATE"]); sha = os.environ["PRODUCT"]
FOLDER, FILE, SHA = "<후보-저장소-폴더>", "<01b-1용-후보-환경-파일>", "<이번-최종-SHA>"


def sh(text): return subprocess.run(["sudo", "bash", "-euc", text], check=True, capture_output=True, text=True).stdout.strip()


def root_file(path, text):
    """The value goes over stdin, never on a command line."""
    subprocess.run(["sudo", "bash", "-euc", f"umask 077; cat > '{path}'"], input=text, text=True, check=True)


def paste(name, values):
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:
        json.dump(values, f); f.flush()
        r = subprocess.run(["sudo", "--preserve-env=PATH", sys.executable, "-B", HERE / "field.py", name, f.name], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def expect(label, name, values, *, good=False, code=None, text=None):
    rc, out = paste(name, values)
    ok = (rc == 0) if good else rc not in (0, 98, 99) and (code is None or rc == code)
    ok = ok and (text is None or text in out)
    print(("ok   " if ok else "FAIL ") + f"{name}: {label} (exit {rc})", flush=True)
    if not ok: print(out[-2500:], flush=True); raise SystemExit(1)
    return out


def step(name, approved, source=sha, receipt=None):
    return {FOLDER: CANDIDATE, FILE: ENV, SHA: source, "<role-release-backup-1.json>": receipt or os.environ["INV_RELEASE_BACKUP_RECEIPT"],
            "'postgres' </dev/null": f"'{approved}' </dev/null"}


def prepare(dsn):
    # Exactly the names the field text lists for candidate-01b1.env, so that a missing one shows here.
    names = ("INV_RELEASE_COMPOSE_PROJECT INV_POSTGRES_VOLUME INV_MINIO_VOLUME INV_CONFIG_VOLUME INV_WORKER_CONFIG_VOLUME INV_MINIO_IMAGE INV_BUSINESS_DSN "
             "INV_RUNTIME_DSN INV_RECOVERY_EPOCH SAINTVISION_DEV_CERT_DIR INV_WEB_AUTH_CONFIG POSTGRES_PASSWORD MINIO_ROOT_USER MINIO_ROOT_PASSWORD").split()
    sh(f"install -d -m 0700 {UPLOAD}")
    root_file(ENV, "".join(f"{n}={os.environ[n]}\n" for n in names) + "INV_UPLOAD_TLS=0\n"); root_file(DSN, dsn + "\n")
    m = json.loads((private / "previous.json").read_text()); m.update(sourceSha=sha, alembicVersion="0090_renewal_survivors")
    image = lambda ref: subprocess.check_output(["docker", "image", "inspect", "-f", "{{.Id}}", ref], text=True).strip()
    for s in ("control-plane", "worker", "observer"):
        m["services"][s] = dict(container="saintvision-" + s, imageId=image(os.environ["INV_RELEASE_COMPOSE_PROJECT"] + "-" + s))
    m["services"]["postgres"]["imageId"] = image("postgres:16-alpine")
    (private / "candidate.json").write_text(json.dumps(m)); return m


def precheck(dsn):
    """Line 448, while the four previous services still run."""
    m = prepare(dsn); old = json.loads((private / "previous.json").read_text())
    def other(name, change, base=m):
        d = json.loads(json.dumps(base)); change(d); p = private / (name + ".json"); p.write_text(json.dumps(d)); return str(p)
    v = lambda **k: {FOLDER: CANDIDATE, FILE: ENV, SHA: k.get("sha", sha), "<이전-4서비스-명세>": k.get("old", str(private / "previous.json")),
                     "<후보-5서비스-명세>": k.get("new", str(private / "candidate.json")), DSN: k.get("dsn", DSN)}
    BAD = "후보 명세 불일치: "
    expect("another commit refused", "precheck", v(sha="0" * 40), text=BAD + "sourceSha")
    expect("candidate at the old revision refused", "precheck", v(new=other("c1", lambda d: d.update(alembicVersion="0074_device_withdrawal"))), text=BAD + "alembicVersion")
    expect("another worker image refused", "precheck", v(new=other("c2", lambda d: d["services"]["worker"].update(imageId="sha256:" + "0" * 64))), text=BAD + "worker.imageId")
    expect("a running image that differs refused", "precheck", v(old=other("c3", lambda d: d["services"]["worker"].update(imageId="sha256:" + "0" * 64), old)), text="DIFFERS")
    expect("the two lists exchanged refused", "precheck", v(old=str(private / "candidate.json"), new=str(private / "previous.json")))
    sh(f"ln -s {DSN} {UPLOAD}/link.dsn"); expect("linked connection file refused", "precheck", v(dsn=UPLOAD + "/link.dsn"))
    expect("accepted", "precheck", v(), good=True, text='"VERIFIED"')


def volumes():
    """Line 488. The fixture made these volumes with the same tool a moment ago; the block makes them again from nothing."""
    api, worker = os.environ["INV_CONFIG_VOLUME"], os.environ["INV_WORKER_CONFIG_VOLUME"]; names = [api, worker, worker + "-observer"]
    subprocess.run(["docker", "volume", "rm", *names], check=True, capture_output=True)
    seen = lambda: subprocess.run(["docker", "volume", "inspect", "-f", "{{.Name}} {{.CreatedAt}} {{json .Labels}}", *names], capture_output=True, text=True).stdout
    v = lambda **k: {FOLDER: CANDIDATE, FILE: ENV, "<PRIVATE_CONFIG_DIR>": str(private / "bundle"), "<BACKEND_IMAGE_ID>": k.get("image", os.environ["BACKEND"]),
                     "<PRIVATE_RUNTIME_DSN_FILE>": k.get("dsn", str(private / "runtime.dsn"))}
    loose = private / "loose.dsn"; loose.write_text(os.environ["INV_RUNTIME_DSN"]); loose.chmod(0o644)
    expect("an image name instead of its number refused", "config-volumes", v(image="pc3fixture-control-plane"), text="rejected")
    expect("a connection file others can read refused", "config-volumes", v(dsn=str(loose)), text="rejected")
    assert not seen().strip(), "a refused attempt left volumes"
    expect("made", "config-volumes", v(), good=True); made = seen(); assert len(made.split("\n")) >= 3 and all(n in made for n in names), made
    expect("existing volumes are not written again", "config-volumes", v(), text="rejected"); assert seen() == made


def inspection(name, manifest, other, configuration):
    """Lines 565 and 875."""
    key = {"inspect-candidate": "<후보-5서비스-role-release-inspection-1.json>", "inspect-returned": "<이전-4서비스-role-release-inspection-1.json>"}[name]
    v = lambda m=manifest, dsn=DSN: {FOLDER: CANDIDATE, key: str(private / m), DSN: dsn}
    expect("the other list refused", name, v(other))
    if name == "inspect-candidate":
        root_file(UPLOAD + "/empty.dsn", ""); root_file(UPLOAD + "/wrong.dsn", "postgresql://postgres:wrong@127.0.0.1:5432/saintvision\n")
        expect("empty connection file refused", name, v(dsn=UPLOAD + "/empty.dsn"), text="INV_RELEASE_INSPECTION_DSN 비어 있음")
        out = expect("failed connection is told apart", name, v(dsn=UPLOAD + "/wrong.dsn"), text="DIFFERS"); print("     says observed=false:", '"observed": false' in out or '"observed":false' in out)
        sh(f"test -L {UPLOAD}/link.dsn"); expect("linked connection file refused", name, v(dsn=UPLOAD + "/link.dsn"))
    out = expect("accepted", name, v(), good=True, text='"VERIFIED"'); assert configuration in out, out


def rehearse(private_dir, bundle, jwt, dsn):
    import failed_upgrade_base as base
    plain, seen = base.run, []
    def run(*args, **kw):
        if "stop" in args and "control-plane" in args: precheck(dsn); seen.append(1)
        return plain(*args, **kw)
    base.run = run; base.previous(private_dir, bundle, jwt, dsn, Path(os.environ["RUNNER_TEMP"]) / "old74"); base.run = plain; assert seen == [1]
    volumes(); plain("bash", "tests/failed_upgrade.sh"); print("All six release blocks accepted", flush=True)


if __name__ == "__main__":
    what = sys.argv[1]
    if what in ("before-migration", "start"):  # called by the rehearsal script; the exit code is the block's
        rc, out = paste(what, step(what, sys.argv[2])); print(out, end="", flush=True); sys.exit(rc)
    if what == "receipt-refusals":
        expect("another commit refused", "before-migration", step("", "postgres", source="0" * 40), text="PC3 refused")
        p = private / "no-time-receipt.json"; d = json.loads(Path(os.environ["INV_RELEASE_BACKUP_RECEIPT"]).read_text()); del d["backupCompletedAt"]; p.write_text(json.dumps(d))
        expect("receipt without a time refused", "before-migration", step("", "postgres", receipt=str(p)), text="PC3 refused")
    elif what == "candidate": inspection("inspect-candidate", "candidate.json", "previous.json", "candidate-five")
    elif what == "returned": inspection("inspect-returned", "previous.json", "candidate.json", "legacy-four")
    else: raise SystemExit(2)
