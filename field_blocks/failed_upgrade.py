"""Takes the place of tests/failed_upgrade.py in the disposable checkout: same fixture, field blocks pasted word for word."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

HERE, CANDIDATE = Path(os.environ.get("FIELD_BLOCKS", ".")), "/opt/field/candidate"
UPLOAD = "/etc/saintvision/upload"; ENV, DSN = UPLOAD + "/candidate-01b1.env", UPLOAD + "/inspection.dsn"
private = Path(os.environ["PRIVATE"]); sha = os.environ["PRODUCT"]
PREVIOUS, ROOT_PRIVATE, VENV = UPLOAD + "/previous.env", "/opt/field/private", "/opt/saintvision/venv/bin/python"
FOLDER, FILE, SHA = "<후보-저장소-폴더>", "<01b-1용-후보-환경-파일>", "<이번-최종-SHA>"


def sh(text): return subprocess.run(["sudo", "bash", "-euc", text], check=True, capture_output=True, text=True).stdout.strip()


def root_file(path, text):
    """The value goes over stdin, never on a command line."""
    subprocess.run(["sudo", "bash", "-euc", f"umask 077; cat > '{path}'"], input=text, text=True, check=True)


def paste(name, values, **more):
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:
        json.dump(dict(values=values, before=more.get("before", ()), answer=more.get("answer")), f); f.flush()
        r = subprocess.run(["sudo", sys.executable, "-B", HERE / "field.py", name, f.name], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def expect(label, name, values, *, good=False, code=None, text=None, **more):
    rc, out = paste(name, values, **more)
    ok = (rc == 0) if good else rc not in (0, 97, 98, 99) and (code is None or rc == code)
    ok = ok and (text is None or text in out)
    print(("ok   " if ok else "FAIL ") + f"{name}: {label} (exit {rc})", flush=True)
    if not ok: print(out[-2500:], flush=True); raise SystemExit(1)
    return out


def no_python(name, values, text=None, **more):
    """The permanent Python is gone. The block has to stop, not take the other one."""
    sh(f"mv {VENV} {VENV}.away")
    try: expect("stops without the permanent Python", name, values, text=text, **more)
    finally: sh(f"mv {VENV}.away {VENV}")


def operator():
    """NB-T0 and NB-T1, pasted first."""
    return [["T0", {}], ["T1", {"<후보 저장소 폴더>": CANDIDATE, "<최종 승인 SHA 40자>": sha, "<비공개 작업 폴더>": ROOT_PRIVATE}]]


def step(name, approved, source=sha, receipt=None):
    return {FOLDER: CANDIDATE, FILE: ENV, SHA: source, "<role-release-backup-1.json>": receipt or os.environ["INV_RELEASE_BACKUP_RECEIPT"],
            "'postgres' </dev/null": f"'{approved}' </dev/null"}


def prepare(dsn):
    # Exactly the names the field text lists for candidate-01b1.env, so that a missing one shows here.
    names = ("INV_RELEASE_COMPOSE_PROJECT INV_POSTGRES_VOLUME INV_MINIO_VOLUME INV_CONFIG_VOLUME INV_WORKER_CONFIG_VOLUME INV_MINIO_IMAGE INV_BUSINESS_DSN "
             "INV_RUNTIME_DSN INV_RECOVERY_EPOCH SAINTVISION_DEV_CERT_DIR INV_WEB_AUTH_CONFIG POSTGRES_PASSWORD MINIO_ROOT_USER MINIO_ROOT_PASSWORD").split()
    sh(f"install -d -m 0700 {UPLOAD}")
    root_file(ENV, "".join(f"{n}={os.environ[n]}\n" for n in names) + "INV_UPLOAD_TLS=0\n"); root_file(DSN, dsn + "\n")
    # previous.env has to do on its own: the same names, the previous pair of volumes and the PostgreSQL image.
    was = dict({n: os.environ[n] for n in names}, INV_CONFIG_VOLUME="prior_api", INV_WORKER_CONFIG_VOLUME="prior_worker", INV_POSTGRES_IMAGE_ID=os.environ["INV_POSTGRES_IMAGE_ID"])
    root_file(PREVIOUS, "".join(f"{n}={v}\n" for n, v in was.items())); sh(f"install -d -m 0700 {ROOT_PRIVATE}")
    m = json.loads((private / "previous.json").read_text()); m.update(sourceSha=sha, alembicVersion="0090_renewal_survivors")
    image = lambda ref: subprocess.check_output(["docker", "image", "inspect", "-f", "{{.Id}}", ref], text=True).strip()
    for s in ("control-plane", "worker", "observer"):
        m["services"][s] = dict(container="saintvision-" + s, imageId=image(os.environ["INV_RELEASE_COMPOSE_PROJECT"] + "-" + s))
    m["services"]["postgres"]["imageId"] = image("postgres:16-alpine")
    (private / "candidate.json").write_text(json.dumps(m)); return m


def precheck(dsn):
    """Line 450, while the four previous services still run."""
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
    no_python("precheck", v())
    expect("accepted", "precheck", v(), good=True, text='"VERIFIED"')


def volumes():
    """Line 490. The fixture made these volumes with the same tool a moment ago; the block makes them again from nothing."""
    api, worker = os.environ["INV_CONFIG_VOLUME"], os.environ["INV_WORKER_CONFIG_VOLUME"]; names = [api, worker, worker + "-observer"]
    subprocess.run(["docker", "volume", "rm", *names], check=True, capture_output=True)
    seen = lambda: subprocess.run(["docker", "volume", "inspect", "-f", "{{.Name}} {{.CreatedAt}} {{json .Labels}}", *names], capture_output=True, text=True).stdout
    v = lambda **k: {FOLDER: CANDIDATE, FILE: ENV, "<PRIVATE_CONFIG_DIR>": str(private / "bundle"), "<BACKEND_IMAGE_ID>": k.get("image", os.environ["BACKEND"]),
                     "<PRIVATE_RUNTIME_DSN_FILE>": k.get("dsn", str(private / "runtime.dsn"))}
    loose = private / "loose.dsn"; loose.write_text(os.environ["INV_RUNTIME_DSN"]); loose.chmod(0o644)
    expect("an image name instead of its number refused", "config-volumes", v(image="pc3fixture-control-plane"), text="rejected")
    expect("a connection file others can read refused", "config-volumes", v(dsn=str(loose)), text="rejected")
    no_python("config-volumes", v())
    assert not seen().strip(), "a refused attempt left volumes"
    expect("made", "config-volumes", v(), good=True); made = seen(); assert len(made.split("\n")) >= 3 and all(n in made for n in names), made
    expect("existing volumes are not written again", "config-volumes", v(), text="rejected"); assert seen() == made


def inspection(name, manifest, other, configuration):
    """Lines 569 and 880."""
    key = {"inspect-candidate": "<후보-5서비스-role-release-inspection-1.json>", "inspect-returned": "<이전-4서비스-role-release-inspection-1.json>"}[name]
    v = lambda m=manifest, dsn=DSN: {FOLDER: CANDIDATE, key: str(private / m), DSN: dsn}
    expect("the other list refused", name, v(other))
    if name == "inspect-candidate":
        root_file(UPLOAD + "/empty.dsn", ""); root_file(UPLOAD + "/wrong.dsn", "postgresql://postgres:wrong@127.0.0.1:5432/saintvision\n")
        expect("empty connection file refused", name, v(dsn=UPLOAD + "/empty.dsn"), text="INV_RELEASE_INSPECTION_DSN 비어 있음")
        out = expect("failed connection is told apart", name, v(dsn=UPLOAD + "/wrong.dsn"), text="DIFFERS"); print("     says observed=false:", '"observed": false' in out or '"observed":false' in out)
        sh(f"test -L {UPLOAD}/link.dsn"); expect("linked connection file refused", name, v(dsn=UPLOAD + "/link.dsn"))
    no_python(name, v())
    out = expect("accepted", name, v(), good=True, text='"VERIFIED"'); assert configuration in out, out


def fresh(name):
    """A backup made after the data services started, with the fixture's own tool."""
    folder = private / name; folder.mkdir(mode=0o700); receipt = folder / "receipt.json"
    receipt.write_text(Path(os.environ["INV_RELEASE_BACKUP_RECEIPT"]).read_text())
    subprocess.run(["bash", "tests/pc3_frozen_copy.sh"], check=True, env=dict(os.environ, PRIVATE=str(folder), INV_RELEASE_BACKUP_RECEIPT=str(receipt)))
    return str(receipt)


def models():
    """Lines 3755 and 3833: the function, then the block that calls it, on the running candidate."""
    stale, receipt = os.environ["INV_RELEASE_BACKUP_RECEIPT"], fresh("models")
    sh("install -d -m 0755 /var/lib/saintvision/models /var/lib/saintvision/models/one; printf '[2,1]' > /var/lib/saintvision/models/one/data.bin; chmod 0644 /var/lib/saintvision/models/one/data.bin")
    api = json.loads((private / "bundle/api.json").read_text()); verifier = private / "verifier.json"
    verifier.write_text(json.dumps(dict(roots=[dict(nodeId=api["workspace"]["nodeId"], contributionId="stc_" + "0" * 26, contributionVersion=1, path="/var/lib/saintvision/models/one")], maxReadBytes=1024)))
    subprocess.run([sys.executable, "tools/prepare_server_config.py", "--image", os.environ["BACKEND"], "--directory", private / "bundle", "--model-verifier-file", verifier,
                    "--volume", "pc3_model_api", "--worker-volume", "pc3_model_worker", "--observer-dsn-file", private / "runtime.dsn"], check=True)
    off, on, other = UPLOAD + "/models-off.env", UPLOAD + "/models-on.env", UPLOAD + "/models-other.env"
    text = sh(f"cat {ENV}") + "\nINV_LOCAL_MODELS=0\n"
    swap = lambda s: s.replace("=" + os.environ["INV_CONFIG_VOLUME"] + "\n", "=pc3_model_api\n").replace("=" + os.environ["INV_WORKER_CONFIG_VOLUME"] + "\n", "=pc3_model_worker\n").replace("INV_LOCAL_MODELS=0", "INV_LOCAL_MODELS=1")
    assert swap(text) != text and "pc3_model_worker" in swap(text)
    root_file(off, text); root_file(on, swap(text)); root_file(other, swap(text) + "INV_EXTRA=1\n")
    v = lambda mode="on", now=off, to=on, act="check", tls="0", r=receipt: {"<on 또는 off>": mode, "<현재 환경 파일>": now, "<대상 환경 파일>": to, "<유효한 백업 영수증>": r, "<check 또는 apply>": act, "<승인된 업로드 TLS 0 또는 1>": tls}
    ready = operator() + [["switch-define", {}]]
    where = lambda: subprocess.run(["docker", "inspect", "-f", "{{.Id}} {{range .Mounts}}{{.Name}} {{end}}", *("saintvision-" + s for s in ("control-plane", "worker", "observer"))], check=True, capture_output=True, text=True).stdout
    def refused(label, values, **more):
        before = where(); expect(label, "switch", values, before=ready, **more); assert where() == before, "a refused switch changed the services"
    refused("another setting differs", v(to=other), text="이외의 환경 차이")
    refused("another upload TLS value", v(tls="1"), text="TLS")
    refused("already off", v(mode="off", now=off, to=on))
    refused("the two files exchanged", v(now=on, to=off))
    refused("a value left open", dict(list(v().items())[1:]), text="채우지 않은 값")
    before = where(); no_python("switch", v(), before=ready); assert where() == before
    out = expect("check", "switch", v(), good=True, text="CHECKED ", before=ready); assert where() == before and "SWITCHED" not in out, out
    refused("a wrong number", v(act="apply"), answer="pc3_model_api 0", text="실행하지 않았습니다")
    refused("a backup older than the data services", v(act="apply", r=stale), answer="pc3_model_api N", text="PC3 refused")
    def healthy(): subprocess.run(["curl", "-fsS", "-o", "/dev/null", "--retry", "30", "--retry-all-errors", "--retry-delay", "1", "http://127.0.0.1:8080/readyz"], check=True)
    data = lambda: subprocess.check_output(["docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", "saintvision-postgres", "saintvision-minio"], text=True)
    kept = data()
    expect("switched on", "switch", v(act="apply"), good=True, answer="pc3_model_api N", text="\nSWITCHED", before=ready); healthy(); assert "pc3_model_api" in where()
    expect("checked on the way back", "switch", v(mode="off", now=on, to=off), good=True, text="CHECKED ", before=ready)
    expect("switched off again", "switch", v(mode="off", now=on, to=off, act="apply"), good=True, answer=os.environ["INV_CONFIG_VOLUME"] + " N", text="\nSWITCHED", before=ready); healthy()
    assert "pc3_model" not in where() and data() == kept


def returned(receipt, recreate):
    """Line 852, in the place of the rehearsal's own return to the four services."""
    v = lambda **k: {"<3-2번에서 정한 유효한 영수증>": k.get("receipt", receipt), "<이전 4서비스 manifest>": k.get("manifest", str(private / "previous.json")),
                     "<none, postgres, minio, postgres minio 중 하나>": k.get("recreate", recreate)}
    ids = lambda: subprocess.check_output(["docker", "ps", "-aq", "--no-trunc", "--filter", "name=saintvision-"], text=True); was = ids(); ready = operator()
    expect("a list that is not allowed", "rollback", v(recreate="minio postgres"), text="RECREATE", before=ready)
    expect("a list that differs from the preflight", "rollback", v(recreate="none"), text="재생성 목록 불일치", before=ready)
    expect("the receipt from before the data services started", "rollback", v(receipt=str(private / "stale.json")), text="PC3 refused", before=ready)
    expect("the list of five services", "rollback", v(manifest=str(private / "candidate.json")), before=ready)
    sh(f"cp -p {PREVIOUS} {PREVIOUS}.kept; echo APPROVED_SHA={'0' * 40} >> {PREVIOUS}")
    expect("an environment file that changes the approved commit", "rollback", v(), text="환경 파일을 읽지 못했습니다", before=ready); sh(f"mv {PREVIOUS}.kept {PREVIOUS}")
    no_python("rollback", v(), before=ready); assert ids() == was, "a refused return changed the services"
    expect("returned to the four services", "rollback", v(), good=True, text="01b-1 되돌리기 4번 복귀 완료", before=ready)


def data_start():
    """Line 2559: both data services are off, as after a power cut."""
    names = ["saintvision-postgres", "saintvision-minio"]; receipt, image = os.environ["INV_RELEASE_BACKUP_RECEIPT"], os.environ["INV_POSTGRES_IMAGE_ID"]
    subprocess.run(["docker", "stop", "saintvision-control-plane", "saintvision-worker", *names], check=True, capture_output=True)
    seen = lambda: subprocess.check_output(["docker", "inspect", "-f", "{{.Id}} {{.State.Status}}", *names], text=True); was = seen(); assert was.count("exited") == 2, was
    v = lambda **k: {"<지금 쓰는 후보 환경 파일>": PREVIOUS, "<마지막 정상 영수증>": k.get("receipt", receipt), "<sha256:으로 시작하는 기록한 PostgreSQL 이미지 ID>": k.get("image", image)}
    ready = operator(); other = private / "other-commit.json"; d = json.loads(Path(receipt).read_text()); d["sourceSha"] = "0" * 40; other.write_text(json.dumps(d))
    expect("an image name instead of its number", "data-start", v(image="postgres:16-alpine"), text="소문자 16진수 64자리", before=ready)
    expect("another image", "data-start", v(image="sha256:" + "0" * 64), text="PC3 refused", before=ready)
    expect("a receipt of another commit", "data-start", v(receipt=str(other)), text="PC3 refused", before=ready)
    no_python("data-start", v(), before=ready); assert seen() == was, "a refused start changed the data services"
    rc, out = paste("data-start", v(), before=ready)
    # The text says: while the service is still getting ready, repeat only the readiness questions.
    print(f"     first answer: exit {rc}", "| ready at once" if rc == 0 else "| " + " / ".join(out.splitlines()[-3:]), flush=True)
    assert rc not in (97, 98, 99) and "Started 2 existing data containers" in out, out
    for args in (["docker", "exec", names[0], "pg_isready", "-U", "postgres", "-d", "saintvision"], ["curl", "-fsS", "http://127.0.0.1:9000/minio/health/live"]):
        for _ in range(60):
            if subprocess.run(args, capture_output=True).returncode == 0: break
            time.sleep(1)
        else: raise SystemExit("data service did not get ready")
    assert seen() == was.replace("exited", "running"); print("ok   data-start: both data services came back as the same containers", flush=True)
    expect("accepted when both already run", "data-start", v(), good=True, text="Started 0 existing data containers", before=ready)
    expect("the older receipt no longer allows a return", "rollback", {"<3-2번에서 정한 유효한 영수증>": receipt, "<이전 4서비스 manifest>": str(private / "previous.json"), "<none, postgres, minio, postgres minio 중 하나>": "none"}, text="PC3 refused", before=ready)


def rehearse(private_dir, bundle, jwt, dsn):
    import failed_upgrade_base as base
    plain, seen = base.run, []
    def run(*args, **kw):
        if "stop" in args and "control-plane" in args: precheck(dsn); seen.append(1)
        return plain(*args, **kw)
    base.run = run; base.previous(private_dir, bundle, jwt, dsn, Path(os.environ["RUNNER_TEMP"]) / "old74"); base.run = plain; assert seen == [1]
    volumes(); plain("bash", "tests/failed_upgrade.sh"); data_start(); print("All release blocks accepted", flush=True)


if __name__ == "__main__":
    what = sys.argv[1]
    if what in ("before-migration", "start"):  # called by the rehearsal script; the exit code is the block's
        rc, out = paste(what, step(what, sys.argv[2])); print(out, end="", flush=True); sys.exit(rc)
    if what == "receipt-refusals":
        for name in ("before-migration", "start"): no_python(name, step("", "postgres"), text="중단: PC3의 영구 Python이 없습니다")
        expect("another commit refused", "before-migration", step("", "postgres", source="0" * 40), text="PC3 refused")
        p = private / "no-time-receipt.json"; d = json.loads(Path(os.environ["INV_RELEASE_BACKUP_RECEIPT"]).read_text()); del d["backupCompletedAt"]; p.write_text(json.dumps(d))
        expect("receipt without a time refused", "before-migration", step("", "postgres", receipt=str(p)), text="PC3 refused")
    elif what == "candidate": inspection("inspect-candidate", "candidate.json", "previous.json", "candidate-five"); models()
    elif what == "returned": inspection("inspect-returned", "previous.json", "candidate.json", "legacy-four")
    elif what == "rollback": returned(sys.argv[2], sys.argv[3])
    else: raise SystemExit(2)
