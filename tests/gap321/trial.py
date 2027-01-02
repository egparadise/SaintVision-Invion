"""Run one block on a disposable GitHub machine, as root, in a terminal. argv: 322 | 323 | 324 | 325 | 326 | 328"""
import errno, hashlib, json, os, pwd, re, select, shutil, signal, subprocess, sys, time
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid():
    sys.exit("disposable hosted machine only")
HERE, WHICH = Path(__file__).resolve().parent, sys.argv[1]
REPO, PY, SHA = Path("/opt/saintvision/repo"), "/opt/saintvision/venv/bin/python", "825de23c349467ee959921bf426ded0194bdb7a8"
PG = "postgres@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
MINIO = "coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
T0 = (HERE / "NB-T0.bash").read_bytes()
assert hashlib.sha256(T0).hexdigest() == "4aa15daca02f90bd483e929aa8d399bf38bf698e1c696d0274e3c2f6fa4c14c9"
BLOCK = (HERE / f"NB-{WHICH}.bash").read_text("utf-8")
passed = 0
digest = lambda b: hashlib.sha256(b).hexdigest()

def sh(*a, **k):
    done = subprocess.run([str(x) for x in a], capture_output=True, text=True, **k)
    assert done.returncode == 0, (a[:4], done.stderr[-600:])
    return done.stdout.strip()

def paste(fields, answer=None, user=None):
    """The block as it is pasted: after NB-T0 in a terminal. Every placeholder has to be filled."""
    text = BLOCK
    for k, v in fields.items():
        text, n = re.subn(rf"(?m)^{k}='[^'\n]*'", lambda m: f"{k}='{v}'", text)
        assert n == 1, k
    script = HERE / f".run-{WHICH}"
    script.write_bytes(T0 + f"\nexport REPO={REPO} PYTHON_BIN={PY} APPROVED_SHA={SHA} PRIVATE=/root PYTHONDONTWRITEBYTECODE=1\n".encode() + text.encode())
    script.chmod(0o644)
    pid, fd = os.forkpty()
    if not pid:
        if user:
            os.setgroups([]); os.setgid(user.pw_gid); os.setuid(user.pw_uid)
        os.execl("/bin/bash", "bash", str(script))
    out, asked, end = b"", 0, time.time() + 400
    while True:
        if not select.select([fd], [], [], max(0, end - time.time()))[0]:
            os.kill(pid, signal.SIGKILL); raise SystemExit("timeout " + out.decode(errors="replace"))
        try: part = os.read(fd, 65536)
        except OSError as e:
            if e.errno == errno.EIO: break
            raise
        if not part: break
        out += part
        if "화면에 나오지 않음): ".encode() in out and not asked:
            assert answer is not None, "asked for a password"
            os.write(fd, answer.encode() + b"\n"); asked = 1
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]); os.close(fd)
    out = out.decode("utf-8", "replace").replace("\r\n", "\n")
    assert f"종료 코드 {status}" in out and "Traceback" not in out, out
    if answer: assert answer not in out, "password shown"
    return status, out

def tree(*roots):
    seen = {}
    for root in map(Path, roots):
        for p in [root, *sorted(root.rglob("*"))] if os.path.lexists(root) else []:
            s = p.lstat(); seen[str(p)] = (oct(s.st_mode), s.st_uid, s.st_gid, digest(p.read_bytes()) if p.is_file() and not p.is_symlink() else os.readlink(p) if p.is_symlink() else "")
    return seen

def ok(name, fields, marker, **k):
    global passed
    status, out = paste(fields, **k)
    assert status == 0 and re.search("(?m)^" + re.escape(marker), out), (name, out)
    passed += 1; print("PASS", name, flush=True)
    return out

def no(name, fields, why, *roots, **k):
    global passed
    before = tree(*roots); status, out = paste(fields, **k)
    assert status != 0 and why in out, (name, out)
    assert tree(*roots) == before, (name, "changed files")
    passed += 1; print("PASS refused", name, flush=True)

def value(out, key): return re.search(rf"(?m)^{key}='([^'\n]*)'$", out)[1]

def put(path, data, mode=0o600, uid=0):
    path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data if isinstance(data, bytes) else data.encode()); path.chmod(mode); os.chown(path, uid, uid)
    return path

def product(code, *args, user=None, env=None):
    """The product's or the field tool's own reader, over what the block placed."""
    head = f"import sys; sys.path[:0]={[str(REPO / p) for p in ('tools', 'src', 'services/control-plane/src')]!r}\n"
    return sh(PY, "-IB", "-c", head + code, *args, cwd=REPO, env={**os.environ, **(env or {})}, **({} if user is None else dict(user=user.pw_uid, group=user.pw_gid, extra_groups=os.getgrouplist(user.pw_name, user.pw_gid))))

def pg(name, word, *more, db="saintvision"):
    sh("docker", "run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=" + word, "-e", "POSTGRES_DB=" + db, *more, PG)
    for _ in range(90):
        if subprocess.run(["docker", "exec", name, "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", db, "-Atc", "select 1"], capture_output=True).stdout == b"1\n": return sh("docker", "inspect", "-f", "{{.Id}}", name)
        time.sleep(1)
    raise SystemExit("database")

def new_data(project, minio_id=None):
    """NB-231's folder for a running saintvision-postgres (and saintvision-minio)."""
    out, word = Path("/root/new-data"), os.urandom(32).hex()
    sh("docker", "volume", "create", "trial-pg")
    label = ("--label", "com.docker.compose.project=" + project)
    pg("saintvision-postgres", word, *label, "-p", "127.0.0.1:5432:5432", "-v", "trial-pg:/var/lib/postgresql/data")
    row = lambda n, v: dict(zip(("container", "image", "startedAt"), sh("docker", "inspect", "-f", "{{.Id}} {{.Image}} {{.State.StartedAt}}", "saintvision-" + n).split()), volume=v)
    data = dict(schemaVersion=1, project=project, postgres=row("postgres", "trial-pg"))
    if minio_id:
        sh("docker", "volume", "create", "trial-store")
        sh("docker", "run", "-d", "--name", "saintvision-minio", *label, "-v", "trial-store:/data", "--entrypoint", "sleep", MINIO, "3600")
        data["minio"] = row("minio", "trial-store")
    out.mkdir(mode=0o700)
    raw = put(out / "data-services.json", json.dumps(data, indent=1) + "\n").read_bytes()
    epoch = "11111111-2222-4333-8444-555555555555"
    put(out / "server.env", f"INV_RELEASE_COMPOSE_PROJECT={project}\nINV_RECOVERY_EPOCH={epoch}\nPOSTGRES_PASSWORD={word}\nINV_MINIO_IMAGE={MINIO}\n")
    return out, digest(raw), word, epoch

def t322():
    src, home = Path("/home/runner/s0"), Path("/root/s0-legacy")
    src.mkdir(); key = Path("/root/k.pem")
    for n in ("ca", "devices", "login-ca"):
        sh("openssl", "req", "-x509", "-newkey", "ed25519", "-nodes", "-keyout", key, "-subj", "/CN=" + n, "-days", "9", "-out", src / (n + ".pem"))
    (src / "devices.pem").write_bytes((src / "devices.pem").read_bytes() + (src / "ca.pem").read_bytes())
    (src / "signer.pub").write_bytes(os.urandom(32)); (src / "search.md").write_text("원장 보관 위치와 백업, 보관자, 확인 시각, 미발견 결론\n", "utf-8")
    sh("chown", "-R", "runner", src)
    names = dict(SEARCH_SHA="search.md", CA_SHA="ca.pem", DEV_SHA="devices.pem", SIGN_SHA="signer.pub", LOGIN_SHA="login-ca.pem")
    f = lambda **k: dict(dict(FROM=src, **{a: digest((src / b).read_bytes()) for a, b in names.items()}), **k)
    marker = "S0_LEGACY_READY /root/s0-legacy"
    no("hash", f(CA_SHA="ab" * 32), "해시가 승인한 값과 다릅니다", home)
    no("placeholder", {}, "채우지 않은 값", home)
    good = (src / "ca.pem").read_bytes()
    (src / "ca.pem").write_bytes(good + key.read_bytes()); no("private key", f(), "개인 키가 들어 있습니다", home)
    (src / "ca.pem").write_bytes(good + b"note\n"); no("other text", f(), "다른 내용이 있습니다", home)
    (src / "ca.pem").unlink(); (src / "ca.pem").symlink_to(key); no("link", f(CA_SHA=digest(good)), "중단", home)
    (src / "ca.pem").unlink(); (src / "ca.pem").write_bytes(good)
    sig = (src / "signer.pub").read_bytes(); (src / "signer.pub").write_bytes(sig[:31]); no("signer size", f(), "32바이트", home); (src / "signer.pub").write_bytes(sig)
    os.chmod("/root", 0o770); no("open parent", f(), "다른 계정이 바꿀 수 있습니다", home); os.chmod("/root", 0o700)
    out = ok("first", f(), marker); shot = tree(home); ok("again", f(), marker); assert tree(home) == shot
    (home / "public/ca.pem").unlink(); ok("cut off", f(), marker); assert tree(home) == shot
    old = good; (src / "ca.pem").write_bytes((src / "login-ca.pem").read_bytes()); no("different there", f(), "내용이 다른 파일이 이미 있습니다", home); (src / "ca.pem").write_bytes(old)
    put(home / "public/extra", "x"); no("unknown there", f(), "모르는 것이 있습니다", home); (home / "public/extra").unlink()
    (home / "search.md").chmod(0o644); no("mode", f(), "고치지 말고 알립니다", home); (home / "search.md").chmod(0o600)
    no("not root", f(), "root 셸", user=pwd.getpwnam("runner"))
    for k, n in names.items(): assert value(out, k) == digest((src / n).read_bytes())
    product("from pathlib import Path\nfrom node_transition_approval import secure\n[secure(Path(a)) for a in sys.argv[1:]]", value(out, "SEARCH"), value(out, "LOGIN_CA"), *(value(out, "LEGACY_DIR") + "/" + n for n in ("ca.pem", "devices.pem", "signer.pub")))

def t323():
    top = Path("/run/sv-move-db"); word = "a b:c\\d'" + os.urandom(6).hex()
    sh("docker", "pull", "-q", PG)
    old = pg("trial-old", word, "-p", "127.0.0.1:5544:5432", db="olddb")
    none = dict(DB="none", DB_NAME="none", OUT="none", PIN="none"); o = dict(none, STEP="old", DB=old, DB_NAME="olddb")
    out, pin, secret, _ = new_data("trial"); n = dict(none, STEP="new", OUT=out, PIN=pin)
    see = "import os, sys; sys.path.insert(0, sys.argv[1]); import move68\nwith move68.connect() as c: print(move68.one(c, 'select current_database()'), len(move68.identity(c, online=True)))"
    def reads(which, db):
        for a in ("service", "pass"): product("import sys; sys.path.insert(0, sys.argv[1]); import move68\nfrom pathlib import Path\nmove68.private(Path(sys.argv[2]))", HERE, top / which / a)
        env = dict(PGSERVICE="move", PGSERVICEFILE=str(top / which / "service"), PGPASSFILE=str(top / which / "pass"))
        assert product(see, HERE, env=env) == db + " 64"
        assert sh("psql", "-XAtw", "-c", "select current_user", env={**os.environ, **env}) == "postgres"
    no("wrong password", o, "DB에 접속하지 못했습니다", top, answer="not it")
    no("mixed fields", dict(o, OUT=out), "STEP에 맞는 칸", top)
    no("wrong database name", dict(o, DB_NAME="nope"), "DB에 접속하지 못했습니다", top, answer=word)
    ok("old", o, "MOVE_DB_OPEN old olddb", answer=word); shot = tree(top); reads("old", "olddb")
    ok("old again without typing", o, "MOVE_DB_OPEN old olddb"); assert tree(top) == shot
    no("new wrong pin", dict(n, PIN="ab" * 32), "승인한 것이 아닙니다", top)
    text = ok("new", n, "MOVE_DB_OPEN new saintvision"); assert secret not in text; reads("new", "saintvision")
    ok("new again", n, "MOVE_DB_OPEN new saintvision")
    kept = (top / "new/pass").read_bytes(); put(top / "new/pass", kept.replace(secret.encode(), b"0" * 64)); no("different password there", n, "이 블록이 놓은 내용이 아닙니다", top)
    no("same shape but not this block's", dict(none, STEP="close-new"), "이 블록이 놓은 내용이 아닙니다", top); put(top / "new/pass", kept)
    record = (top / "new.json").read_bytes(); (top / "new.json").unlink(); no("no record, open", n, "만든 기록이 없는", top); no("no record, close", dict(none, STEP="close-new"), "만든 기록이 없는", top); put(top / "new.json", record)
    put(top / "new/.pass.part", kept[:20]); no("unfinished file is kept", dict(none, STEP="close-new"), "모르는 것이 있습니다", top); (top / "new/.pass.part").unlink()
    put(top / "new/other", "x"); no("unknown there", dict(none, STEP="close-new"), "모르는 것이 있습니다", top); (top / "new/other").unlink()
    put(top / "new/service", "x"); no("foreign content is not removed", dict(none, STEP="close-new"), "이 블록이 놓은 내용이 아닙니다", top); (top / "new/service").unlink()
    ok("cut off", n, "MOVE_DB_OPEN new saintvision"); reads("new", "saintvision")
    sh("docker", "stop", "trial-old"); no("old stopped", o, "켜져 있지 않습니다", top)
    for w in ("old", "new", "new"): ok("close " + w, dict(none, STEP="close-" + w), "MOVE_DB_CLOSED " + w)
    assert not list(top.iterdir())

def t324():
    user = pwd.getpwnam("runner"); top = Path("/srv/sv-backup"); wal, base = Path("/mnt/sv-wal"), Path("/mnt/sv-base")
    os.chmod("/mnt", 0o755); sh("docker", "pull", "-q", PG); pg("saintvision-postgres", "x")
    f = lambda **k: dict(dict(WHO="runner", TOP=top, RECIPIENT="age1" + "q" * 58, MIN_FREE="2", FAR_HOST="sv-archive@127.0.0.1", FAR_TOP="/srv/sv-archive"), **k); marker = "BACKUP_FOLDERS_READY runner"; all_ = (top, wal, base); rec = Path("/root/sv-backup-folders.json"); done = rec.with_suffix(".done")
    no("too little", f(MIN_FREE="1"), "MIN_FREE는 2 이상", *all_)
    no("home", f(TOP="/home/runner/b"), "읽지 못합니다", *all_)
    no("secret key", f(RECIPIENT="AGE-SECRET-KEY-1" + "Q" * 58), "형식", *all_)
    no("no such account", f(WHO="nobody-here"), "중단", *all_)
    wal.mkdir(0o700); os.chown(wal, user.pw_uid, user.pw_gid); put(wal / "x", "x"); no("seen not empty", f(), "비어 있지 않습니다", *all_); shutil.rmtree(wal)
    top.mkdir(0o700); no("empty folder of somebody", f(), "고치지 말고 알립니다", *all_, rec); top.rmdir()
    base.mkdir(0o700); no("root's empty folder without a record", f(), "고치지 말고 알립니다", *all_, rec); base.rmdir()
    out = ok("first", f(), marker); shot = tree(*all_); ok("again", f(), marker); assert tree(*all_) == shot
    (top / "work").rmdir(); no("lost folder", f(), "다 만든 뒤에 없어졌습니다", *all_)
    top.rename("/srv/away"); no("whole TOP lost", f(), "다 만든 뒤에 없어졌습니다", *all_, rec); Path("/srv/away").rename(top)
    done.rename("/root/d"); top.rename("/srv/away"); done.write_bytes(Path("/root/d").read_bytes()); done.chmod(0o600); rec.rename("/root/r"); no("record lost", f(), "만든 기록이 없어졌습니다", *all_, done); Path("/root/r").rename(rec); Path("/srv/away").rename(top); done.unlink()
    no("other PC4", f(FAR_HOST="sv-archive@192.0.2.4"), "다른 계정, 폴더, PC4 값", *all_, rec)
    (top / "pitr.json").unlink(); (top / "failure-domains.json").unlink(); base.rmdir(); base.mkdir(0o700); ok("cut off", f(), marker); assert tree(*all_) == shot
    (top / "wal").rename("/srv/w"); (top / "wal").symlink_to("/srv/w"); no("linked folder", f(), "고치지 말고 알립니다", *all_); (top / "wal").unlink(); Path("/srv/w").rename(top / "wal")
    os.chown(top / "base", 0, 0); no("owner", f(), "고치지 말고 알립니다", *all_); os.chown(top / "base", user.pw_uid, user.pw_gid)
    no("different there", f(RECIPIENT="age1" + "p" * 58), "내용이 다른 파일이 이미 있습니다", *all_)
    (top / "wal").chmod(0o750); no("mode", f(), "고치지 말고 알립니다", *all_); (top / "wal").chmod(0o700)
    (top / "other").mkdir(); no("unknown there", f(), "TOP에 모르는 것이 있습니다", *all_); (top / "other").rmdir()
    sh("mount", "-t", "tmpfs", "none", wal); no("unknown mount", f(), "모르는 것이 연결돼", *all_); sh("umount", wal)
    sh("useradd", "-m", "sv-archive"); far = Path("/srv/sv-archive"); wrong = Path("/srv/other"); ssh = Path(pwd.getpwnam("sv-archive").pw_dir) / ".ssh"; key = Path("/home/runner/k")
    for n in ("wal", "base"): [(d / n).mkdir(parents=True) or shutil.chown(d / n, "sv-archive") for d in (far, wrong)]
    link = lambda *a: sh("sudo", "-u", "runner", *a); link("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key)
    ssh.mkdir(0o700); put(ssh / "authorized_keys", Path(str(key) + ".pub").read_bytes()); sh("chown", "-R", "sv-archive", ssh); sh("systemctl", "start", "ssh")
    mount = lambda src, to: link("sshfs", "-o", f"BatchMode=yes,StrictHostKeyChecking=no,IdentityFile={key}", f"sv-archive@127.0.0.1:{src}", to)
    mount(far / "base", wal); no("other folder connected", f(), "모르는 것이 연결돼", top, rec); sh("umount", wal)
    mount(wrong / "wal", wal); no("same name under another TOP", f(), "모르는 것이 연결돼", top, rec); sh("umount", wal)
    mount(far / "wal", wal); assert "ALREADY_CONNECTED /mnt/sv-wal" in ok("connected by sshfs", f(), marker)
    (top / "base").chmod(0o755); no("local folder is still checked", f(), "고치지 말고 알립니다", top, rec); (top / "base").chmod(0o700); sh("umount", wal)
    config, where = value(out, "CONFIG"), value(out, "MAP")
    assert product("from pathlib import Path\nimport pitr_archive as p\ns = p.Site(Path(sys.argv[1])); print(s.keep_days, s.offsite, s.archive, s.backups, s.server()['recovering'])", config, user=user) == f"14 {wal}/wal {top}/wal {top}/base False"
    product("import json\nfrom pathlib import Path\nfrom saintvision.services import off_site_backup as o\nprint(o.FailureDomains.from_document(json.loads(Path(sys.argv[1]).read_text())))", where, user=user)
    assert value(out, "KEEP") == str(top / "base") and value(out, "WORK") == str(top / "work")

def t325():
    project, tools = "trialnew", Path("/root/c19-inputs")
    jobs = [subprocess.Popen(["docker", "pull", "-q", i]) for i in (PG, MINIO)]; assert not any(j.wait() for j in jobs)
    sh("docker", "tag", PG, "postgres:16-alpine")
    build = lambda *tags: sh("docker", "build", "-q", *(a for t in tags for a in ("-t", t)), "-", input=f"FROM scratch\nLABEL org.opencontainers.image.revision={SHA}\nLABEL n={tags[0]}\n")
    roles = [f"{project}-{r}" for r in ("control-plane", "worker", "observer")]; ident = build(*roles)
    out, pin, secret, epoch = new_data(project, True)
    sql = lambda q: sh("docker", "exec", "saintvision-postgres", "psql", "-XAtq", "-U", "postgres", "-d", "saintvision", "-c", q)
    sql(f"create schema inv; create table inv.control_epoch(epoch uuid, singleton bool); insert into inv.control_epoch values ('{epoch}', true)")
    approval = put(Path("/root/sv-images/approval.json"), json.dumps(dict(revision=SHA, project=project, backend=dict(revision=SHA, imageId=ident, manifest="sha256:" + "0" * 64)))); approval.parent.chmod(0o700)
    src = Path("/home/runner/release"); index = dict(sha=SHA); h = lambda c: c * 64
    for name in ("node", "workload"):
        row = dict(approvalPathSHA256=h("1"), archive=h("2"), executable=h("3"), python=h("4"), imageId="sha256:" + h("5"), manifest="sha256:" + h("6"), platform="linux/amd64", revision=SHA, tag=f"localhost/sv-{name}-candidate:{SHA}")
        raw = json.dumps(row).encode(); put(src / f"reviewed-{name}-linux-amd64/evidence.json", raw, 0o644)
        index[f"reviewed-{name}-linux-amd64"] = dict(row, run=1, artifact=2, expires="x", zip="x", files=[], evidenceSHA256=digest(raw))
    images = put(src / "images.json", json.dumps(index), 0o644).read_bytes()
    f = lambda **k: dict(dict(OUT=out, DATA_SHA=pin, IMAGE_PIN=digest(approval.read_bytes()), FROM=src, IMAGES_SHA=digest(images)), **k); marker = "RELEASE_INPUTS_READY"
    no("no tool yet", f(), "먼저 NB-313", tools)
    put(tools / "site_inputs.py", (HERE / "site_inputs.py").read_bytes()); tools.chmod(0o700)
    assert digest((tools / "site_inputs.py").read_bytes()) == "b8936e91048dec9b3153b70a235e93ad6b71d808e3944357b24dc01599bef964"
    no("data hash", f(DATA_SHA=h("ab")[:64]), "승인한 것이 아닙니다", tools)
    no("approval hash", f(IMAGE_PIN=h("ab")[:64]), "NB-255에서 승인한", tools)
    no("images hash", f(IMAGES_SHA=h("ab")[:64]), "해시가 승인한 값과", tools)
    ev = src / "reviewed-node-linux-amd64/evidence.json"; kept = ev.read_bytes(); ev.write_bytes(kept + b" "); no("evidence", f(), "해시가 승인한 값과", tools); ev.write_bytes(kept)
    sql("update inv.control_epoch set epoch=gen_random_uuid()"); no("epoch", f(), "복구 세대", tools); sql(f"update inv.control_epoch set epoch='{epoch}'")
    build(roles[1]); no("other worker image", f(), "승인한 이미지가 아닙니다: worker", tools); sh("docker", "tag", ident, roles[1])
    text = ok("first", f(), marker); assert secret not in text; shot = tree(tools); ok("again", f(), marker); assert tree(tools) == shot
    (tools / "images/images.json").unlink(); ok("cut off", f(), marker); assert tree(tools) == shot
    card = tools / "candidate/card.json"; kept = card.read_bytes(); put(card, kept + b" "); no("different there", f(), "내용이 다른 파일이 이미 있습니다", tools); put(card, kept)
    put(tools / "images/other", "x"); no("unknown there", f(), "모르는 것이 있습니다", tools); (tools / "images/other").unlink()
    run = lambda *a: sh(PY, "-IB", tools / "site_inputs.py", *a)
    made = run("candidate", SHA, tools / "candidate", *(value(text, k) for k in ("CARD_SHA", "ENV_FILE", "ENV_SHA", "DATA_FILE", "DATA_SHA"))); assert "CHECKED candidate" in made, made
    print("PASS NB-196 tool CHECKED candidate"); made = tools / "candidate/candidate.json"; kept = made.read_bytes(); assert "CANDIDATE_ALREADY_MADE " + digest(kept) in ok("after NB-196", f(), marker)
    put(made, kept.replace(b"saintvision-worker", b"saintvision-w0rker")); no("candidate of another card", f(), "지금 카드의 결과가 아닙니다", tools); put(made, kept)
    (tools / "candidate/card.json").unlink(); no("candidate without card", f(), "card.json 없이", tools)

def t326():
    disk, made = Path("/srv/keep"), put(Path("/root/sv-archive/made"), "/srv/sv-archive\nx\n"); made.parent.chmod(0o700); Path("/srv/sv-archive").mkdir(mode=0o755)
    f = lambda **k: dict(dict(DISK=disk, USE="S4-new-1"), **k); disk.mkdir(mode=0o755)
    no("same disk", f(), "운영체제와 같은 물리 디스크", disk)
    no("no such disk", f(DISK="/srv/none"), "중단", "/srv")
    no("inside the archive account", f(DISK="/srv/sv-archive", ACCEPT="same"), "기록 보관 계정의 폴더", "/srv/sv-archive")
    no("name", f(USE="../x"), "형식", disk)
    sh("truncate", "-s", "64M", "/root/disk.img"); sh("mkfs.ext4", "-q", "/root/disk.img"); sh("mount", "-o", "loop", "/root/disk.img", disk)
    assert os.stat(disk).st_dev != os.stat("/").st_dev; no("other filesystem on the same drive", f(), "같은 물리 디스크", disk); sh("umount", disk)
    sh("mount", "-t", "tmpfs", "none", disk, "-o", "mode=755"); no("unknown drive", f(), "알아낼 수 없습니다", disk); no("same is not unknown", f(ACCEPT="same"), "알아낼 수 없습니다", disk); sh("umount", disk)
    sh("modprobe", "brd", "rd_nr=1", "rd_size=65536"); sh("mkfs.ext4", "-q", "/dev/ram0"); sh("mount", "/dev/ram0", disk)
    out = ok("first", f(), "RECEIPT_STORE_READY S4-new-1"); assert "DISK separate" in out; shot = tree(disk); ok("again", f(), "RECEIPT_STORE_READY S4-new-1"); assert tree(disk) == shot
    store = Path(value(out, "STORE")); assert sh("stat", "-c", "%u:%a", store) == "0:700" and not list(store.iterdir())
    put(store / "release.tar.age", "x"); no("used", f(), "이미 쓴 폴더", disk); ok("next", f(USE="S4-api-1"), "RECEIPT_STORE_READY S4-api-1")
    disk.chmod(0o777); no("open disk", f(USE="S12-1"), "다른 계정이 바꿀 수 있습니다", disk); disk.chmod(0o755)
    sh("umount", disk); assert "DISK same" in ok("same disk approved", f(ACCEPT="same"), "RECEIPT_STORE_READY")

def t328():
    kit, home = Path("/root/sv-tools/db-move"), Path("/root/sv-move-check-1")
    for n in ("move.sh", "move68.py", "replace_guard.py"): put(kit / n, (HERE / n).read_bytes())
    for d in (kit, kit.parent): d.chmod(0o700)
    f = lambda **k: dict(dict(STEP="up", NAME=home.name, PACKAGE="16.16", OLD_DB_BYTES="1000000"), **k); marker = "PC4_MOVE_DB_READY sv-move-check-1"
    things = lambda: sorted(sh("docker", "ps", "-aq", "--no-trunc").split()) + sorted(sh("docker", "volume", "ls", "-q").split())
    def refused(name, fields, why, *roots):
        before = things(); no(name, fields, why, *(roots or (home,))); assert things() == before, name
    refused("image missing", f(), "내려받지 않았습니다"); assert not sh("docker", "image", "ls", "-q", "postgres")
    sh("docker", "pull", "-q", PG)
    package, = [v[11:] for v in json.loads(sh("docker", "image", "inspect", PG))[0]["Config"]["Env"] if v.startswith("PG_VERSION=")]; base = f
    f = lambda **k: base(**dict(dict(PACKAGE=package), **k))
    home.mkdir(0o700); refused("folder without a record", f(), "만든 기록이 없는"); home.rmdir()
    refused("package", f(PACKAGE="16.1"), "PC3과 다릅니다"); refused("disk", f(OLD_DB_BYTES="9" * 14), "디스크가 모자랍니다")
    sh("docker", "volume", "create", home.name); refused("foreign volume", f(), "이미 있습니다"); sh("docker", "volume", "rm", home.name)
    sh("docker", "create", "--name", home.name, PG); refused("foreign container", f(), "이미 있습니다"); sh("docker", "rm", "-v", home.name)
    other = pg("bystander", "x"); still = lambda: sh("docker", "inspect", "-f", "{{.State.StartedAt}} {{.State.Running}}", other); was = still()
    out = ok("up", f(), marker); shot = tree(home / "service", home / "pass", home / "made"); ok("up again", f(), marker); assert tree(home / "service", home / "pass", home / "made") == shot
    word = (home / "pass").read_text().strip().rsplit(":", 1)[1]; box = sh("docker", "inspect", home.name)
    pid = sh("docker", "inspect", "-f", "{{.State.Pid}}", home.name); env = Path(f"/proc/{pid}/environ").read_bytes().decode() + sh("docker", "logs", home.name) + sh("docker", "exec", home.name, "env")
    assert all(word not in t for t in (out, box, env, sh("ps", "axwwe"))), "password leaked"
    b = json.loads(box)[0]; assert (b["HostConfig"]["NetworkMode"], b["HostConfig"]["RestartPolicy"]["Name"]) == ("none", "no") and not b["NetworkSettings"]["Ports"]
    print("PASS no port, no restart, password in the file only")
    assert subprocess.run(["docker", "exec", home.name, "psql", "-XAtw", "-U", "postgres", "-c", "select 1"], capture_output=True).returncode, "login without a password"
    bundle = Path("/root/bundle"); bundle.mkdir(mode=0o700); ref = put(Path("/root/ref.json"), json.dumps({"r": 1})); enc = lambda v: json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()
    pinned = digest(enc({"r": 1})); manifest = dict(origin="x", data={}, archive="x", ref=pinned); put(bundle / "manifest.json", enc(manifest)); put(bundle / "snapshot.dump", "x")
    move = lambda *a: sh("env", "-i", "PATH=/usr/lib/postgresql/16/bin:/usr/bin:/bin", "HOME=/root", "SPACE_RECORD=x", "SPACE_PIN=x", f"REPO={REPO}", f"APPROVED_SHA={SHA}", f"PYTHON_BIN={PY}", "PGSERVICE=move", "PGSERVICEFILE=" + value(out, "service"), "PGPASSFILE=" + value(out, "pass"),
                        f"BUNDLE={bundle}", f"REF_FILE={ref}", f"REF_PIN={pinned}", "MANIFEST=" + digest(enc(manifest)), "TARGET=", "bash", kit / "move.sh", *a)
    target = move("empty"); assert re.fullmatch("EMPTY_TARGET [0-9a-f]{64}", target); print("PASS NB-229b move empty"); passed_target = target
    dump = sh("/usr/lib/postgresql/16/bin/pg_dump", "-w", "-d", "service=move", env={**os.environ, "PGSERVICEFILE": value(out, "service"), "PGPASSFILE": value(out, "pass")}); assert "PostgreSQL database dump" in dump
    refused("wrong name to stop", f(STEP="stop", NAME="sv-move-none"), "컨테이너가 없습니다")
    stopped = ok("stop", f(STEP="stop"), "PC4_MOVE_DB_STOPPED"); assert all(f"KEPT {w}" in stopped for w in (f"VOLUME {home.name}", f"FILE {home}/pass", f"FILE {home}/service")); ok("stop again", f(STEP="stop"), "PC4_MOVE_DB_STOPPED"); assert home.name in sh("docker", "volume", "ls", "-q")
    ok("up after stop", f(), marker); assert move("empty") == passed_target
    sh("psql", "-XAtwq", "-d", "service=move", "-c", "create table t()", env={**os.environ, "PGSERVICEFILE": value(out, "service"), "PGPASSFILE": value(out, "pass")}); refused("already restored", f(), "빈 DB가 아닙니다")
    ok("stop used", f(STEP="stop"), "PC4_MOVE_DB_STOPPED")
    ok("up again for the stop checks", f(NAME="sv-move-check-3"), "PC4_MOVE_DB_READY sv-move-check-3"); third = Path("/root/sv-move-check-3.json"); kept = third.read_bytes(); g = lambda: f(STEP="stop", NAME="sv-move-check-3")
    third.unlink(); refused("stop without the record", g(), "만든 기록이 없습니다", third); put(third, kept.replace(b"volume", b"volum2")); refused("stop with another record", g(), "내용이 다른 파일", third); refused("a refused stop lists what is left", g(), "KEPT VOLUME sv-move-check-3", third); put(third, kept)
    assert sh("docker", "inspect", "-f", "{{.State.Running}}", "sv-move-check-3") == "true"; ok("stop third", g(), "PC4_MOVE_DB_STOPPED")
    two = "sv-move-check-2"; h2 = Path("/root") / two; ok("second name", f(NAME=two), "PC4_MOVE_DB_READY " + two); ok("stop second", f(STEP="stop", NAME=two), "PC4_MOVE_DB_STOPPED")
    sh("docker", "rm", two); refused("container lost", f(NAME=two), "빈 폴더가 아닙니다", h2)
    (h2 / "socket").rename("/root/s"); (h2 / "socket").symlink_to("/root/s"); refused("socket is a link", f(NAME=two), "빈 폴더가 아닙니다", h2)
    (h2 / "made").unlink(); refused("cut off while making", f(NAME=two), "중간에 끊긴 볼륨", h2); refused("what is left is listed", f(NAME=two), "KEPT VOLUME " + two, h2)
    assert still() == was; print("PASS other container untouched")

try:
    globals()["t" + WHICH]()
finally:
    (HERE / f".run-{WHICH}").unlink(missing_ok=True)
assert not list((REPO / "tools").rglob("__pycache__")), "pycache"
print(f"NB{WHICH}_PASS {passed}")
