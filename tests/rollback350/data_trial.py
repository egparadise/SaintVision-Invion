"""Real NB-231, NB-256 and the product's compose file on a throwaway machine; the old stack is seven stand-in containers."""
import hashlib, json, os, secrets, subprocess, sys, time, uuid
from pathlib import Path
from term import Term, expect
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
REPO, SHA, MINIO = os.environ["SV_REPO"], os.environ["SV_SHA"], os.environ["SV_MINIO"]
def sh(*a, check=True): return subprocess.run(a, check=check, capture_output=True, text=True).stdout.strip()
def docker(*a, **k): return sh("docker", *a, **k)
os.umask(0o077)
env = dict(REPO=REPO, APPROVED_SHA=SHA, PYTHON_BIN=sys.executable, PYTHONDONTWRITEBYTECODE="1", PRIVATE="/root/private")
t, raw = Term(env), Term(env, bracketed=False)
image = docker("image", "inspect", "-f", "{{.Id}}", "postgres:16-alpine")
W = Path("/var/lib/sv-old-stack"); W.mkdir(mode=0o700); record = W / "record"
old = [docker("run", "-d", "--restart", "unless-stopped", "--entrypoint", "sleep", "postgres:16-alpine", "infinity") for _ in range(7)]
record.write_text("".join(f"{i}|{image}|true|unless-stopped:0\n" for i in old) + f"MARK|0074_x {uuid.uuid4()}\n")
def stack(on): docker("start" if on else "kill", *old)
def names(v): return dict(PROJECT=v, OUT="/root/" + v, PG_IMAGE_ID=image, MINIO_IMAGE=MINIO, NGINX_IMAGE_ID=image, PG_VOLUME=v + "-pg", MINIO_VOLUME=v + "-store", API_VOLUME=v + "-api", WORKER_VOLUME=v + "-worker")
def digest(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
stack(False); one, two = names("trialone"), names("trialtwo"); OUT = one["OUT"]
expect("NB-231 check", t.run("NB-231.bash", STEP="check", **one), 0, "^NEW_DATA_CAN_START")
expect("NB-231 up", t.run("NB-231.bash", STEP="up", **one), 0, "^NEW_DATA_READY")
S = Path("/etc/saintvision/founding-server"); (S / "public").mkdir(parents=True)
os.chmod("/etc/saintvision", 0o755)
for n in ("control-key.pem", "signer-key.pem", "signer.pub"): (S / n).write_text(secrets.token_hex(20))
keys = {n: digest(S / n) for n in ("control-key.pem", "signer-key.pem", "signer.pub")}
state = lambda o: t.run("NB-256.bash", STEP="state", OUT=o, PIN=digest(o + "/data-services.json"), LEDGER="none", WHO="none")
expect("NB-256 state", state(OUT), 0, "^ADMIN_DSN_PLACED")
U = Path("/etc/saintvision/upload"); U.mkdir()
ids = lambda: {n: docker("inspect", "-f", "{{.Id}}", "saintvision-" + n) for n in ("postgres", "minio")}
made = ids(); pg, store = made["postgres"], made["minio"]
stop = lambda step="stop", term=t, **k: term.run("NB-352.bash", STEP=step, **{"OUT": OUT, **k})
# 352
expect("352 look", stop("look"), 0, "^NEW_DATA_CAN_STOP"); expect("352 look, pasted line by line", stop("look", raw), 0, "^NEW_DATA_CAN_STOP")
docker("create", "--name", "saintvision-worker", "postgres:16-alpine"); expect("352 refuses after a new server was made", stop(), 1, "^중단: 새 서버를 만든 적이"); docker("rm", "saintvision-worker")
docker("exec", "-d", pg, "psql", "-U", "postgres", "-c", "SELECT pg_sleep(600)"); time.sleep(1)
expect("352 refuses while the DB is in use", stop(), 3, "^중단: 새 DB를 쓰는 접속이 1개"); docker("exec", pg, "psql", "-U", "postgres", "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(600)%' AND pid<>pg_backend_pid()"); time.sleep(1)
def ready():
    for _ in range(60):
        if docker("exec", pg, "psql", "-U", "postgres", "-d", "saintvision", "-Atc", "SELECT 1", check=False) == "1": return
        time.sleep(1)
    raise SystemExit("no database")
def archive(v): docker("exec", pg, "psql", "-U", "postgres", "-c", "ALTER SYSTEM SET archive_mode=" + v); docker("restart", pg); ready()
archive("on"); expect("352 refuses while archiving", stop(), 3, "^중단: 기록 보관이 켜져"); archive("off")
sh("cp", "-a", OUT, "/root/other"); expect("352 refuses another OUT", stop(OUT="/root/other"), 1, "^중단: 이번 설치가 만든 볼륨이 아닙니다"); sh("rm", "-r", "/root/other")
expect("352 wrong answer changes nothing", stop(answer=False), 2, "^중단: 대상이나 번호가"); assert ids() == made and docker("inspect", "-f", "{{.State.Running}}", pg, store) == "true\ntrue"
expect("352 stop", stop(), 0, "^NEW_DATA_STOPPED"); expect("352 again", stop(), 0, "^NEW_DATA_STOPPED")
docker("start", store); expect("352 finishes a half stop", stop(), 0, "^NEW_DATA_STOPPED")
assert ids() == made and docker("inspect", "-f", "{{.State.ExitCode}}", pg) == "0" and docker("volume", "ls", "-q").count("trialone") == 2; print("PASS volumes and containers still there")
# 353
keep = lambda step="keep", pin="none", term=t, **k: term.run("NB-353.bash", STEP=step, OUT=OUT, PIN=pin, **k)
expect("353 refuses before the old server is back", keep("look"), 3, "^중단: 옛 서버로 아직 돌아가지 않았습니다")
back = W / "record.back-1000"; record.rename(back); expect("353 refuses while the old server is off", keep("look"), 3, "^중단: 옛 서버 가운데 꺼진 것이"); stack(True)
docker("start", pg); ready(); expect("353 refuses a running one", keep("look"), 3, "^중단: 아직 켜져 있습니다: saintvision-postgres"); docker("stop", pg)
user = docker("run", "-d", "-v", one["PG_VOLUME"] + ":/x", "--entrypoint", "sleep", "postgres:16-alpine", "infinity"); expect("353 refuses a volume in use", keep("look"), 3, "^중단: 켜진 다른 컨테이너가 이 볼륨을"); docker("rm", "-f", user)
lines = back.read_text(); back.write_text(lines.replace(old[0], pg, 1)); expect("353 refuses when the record names it as the server in use", keep("look"), 3, "^중단: 옛 서버 가운데 꺼진 것이|^중단: 지금 쓰는 서버"); back.write_text(lines)
seen = keep("look"); expect("353 look", seen, 0, "^KEEP_PIN [0-9a-f]{64}$"); pin = seen[1].split("KEEP_PIN ")[1][:64]; assert keep("look", term=raw) == seen; print("PASS 353 look, pasted line by line")
expect("353 refuses another PIN", keep(pin="0" * 64), 3, "^중단: look 뒤에 달라졌습니다"); assert ids() == made
stack(False); back.rename(record); expect("NB-231 refuses new names while the old ones are taken", t.run("NB-231.bash", STEP="check", **two), 2, "^중단: 이미 있는 컨테이너입니다: saintvision-postgres"); record.rename(back); stack(True)
docker("rename", pg, "saintvision-postgres-kept-" + pg[:12]); expect("353 finishes after a cut", keep(pin=pin), 0, "^NEW_DATA_KEPT"); expect("353 again", keep(pin=pin), 0, "^NEW_DATA_KEPT")
assert [docker("inspect", "-f", "{{.Name}} {{.State.Running}}", i) for i in (pg, store)] == [f"/saintvision-{n}-kept-{i[:12]} false" for n, i in made.items()]; print("PASS kept under the other names")
expect("352 after keeping", stop(), 0, "^NEW_DATA_STOPPED")
# 354, 355
park = lambda step="keep", term=t, **k: term.run("NB-354.bash", STEP=step, OUT=OUT, **k)
fresh = lambda v, term=t: term.run("NB-355.bash", PROJECT=v["PROJECT"], OUT=v["OUT"], VOLUMES=" ".join(v[k] for k in ("PG_VOLUME", "MINIO_VOLUME", "API_VOLUME", "WORKER_VOLUME")))
Path("/root/sv-backup-db").mkdir()
expect("355 names everything that is left", fresh(one), 3, "이 프로젝트 이름을 쓰는 컨테이너", "이 프로젝트 이름의 망", "이미 있는 볼륨입니다: trialone-pg", "이미 있는 폴더입니다", "NB-240b", "admin.dsn. NB-354"); Path("/root/sv-backup-db").rmdir()
for n in ("operator.id", "requester.uuid", "requester.binding"): (S / n).write_text("x\n")
for n in ("object-store.json", "storage-account.json"): (U / n).write_text(json.dumps(dict(accessKeyId="sample")))
(S / "odd").write_text("x"); expect("354 refuses an unknown file", park("look"), 1, "^중단: 옮길 줄 모르는 것이"); (S / "odd").unlink()
(S / "leaf-rotation.lock").write_text("x"); expect("354 refuses a founding lock", park("look"), 1, "^중단: 창설 잠금이"); (S / "leaf-rotation.lock").unlink()
dsn = (S / "admin.dsn").read_text(); (S / "admin.dsn").write_text(dsn.replace("password=", "password=0")); expect("354 refuses another DB's file", park("look"), 1, "^중단: admin.dsn이 이 OUT의"); (S / "admin.dsn").write_text(dsn)
os.utime(U / "object-store.json", (1, 1)); expect("354 refuses an older storage account", park("look"), 1, "^중단: 저장소 계정이"); os.utime(U / "object-store.json")
expect("354 look", park("look"), 0, "^OLD_ACCESS_LEFT 6"); expect("354 look, pasted line by line", park("look", raw), 0, "^OLD_ACCESS_LEFT 6")
K = Path(OUT, "kept-access"); K.mkdir(); (K / ".admin.dsn.part").write_text("cut"); (K / "operator.id").write_text("x\n")
expect("354 finishes after a cut", park(), 0, "^OLD_ACCESS_KEPT 6"); expect("354 again", park(), 0, "^OLD_ACCESS_NONE 0")
assert sorted(p.name for p in K.iterdir()) == sorted(["admin.dsn", "operator.id", "requester.uuid", "requester.binding", "object-store.json", "storage-account.json"]) and (K / "admin.dsn").read_text() == dsn
assert {n: digest(S / n) for n in keys} == keys and {p.name for p in S.iterdir()} == {*keys, "public"}; print("PASS keys untouched")
expect("355 new names", fresh(two), 0, "^RESTART_NAMES_OK"); expect("355 new names, pasted line by line", fresh(two, raw), 0, "^RESTART_NAMES_OK")
# start again for real
stack(False); back.rename(record)
expect("NB-231 refuses the old volumes", t.run("NB-231.bash", STEP="check", **{**one, "OUT": "/root/x", "PROJECT": "trialx"}), 2, "^중단: 이미 있는 볼륨입니다")
expect("NB-231 up again", t.run("NB-231.bash", STEP="up", **two), 0, "^NEW_DATA_READY"); assert not set(ids().values()) & {pg, store}
expect("NB-256 state again", state(two["OUT"]), 0, "^ADMIN_DSN_PLACED")
assert docker("inspect", "-f", "{{.State.Status}}", pg, store) == "exited\nexited" and docker("volume", "ls", "-q").count("trialone") == 2; print("PASS the kept DB and storage did not change")
assert "POSTGRES_PASSWORD" not in str(seen); print("DATA_TRIAL_DONE")
