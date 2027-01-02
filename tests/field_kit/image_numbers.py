"""The blocks and product tools that compare image numbers, pasted as written after linux.py has loaded the images on the same disposable PC."""
import hashlib, json, os, re, subprocess as sp, sys
from pathlib import Path
from terminal import Terminal, block, BLOCKS
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0
N, SHA, REPO, VENV = sys.argv[1], os.environ["PRODUCT"], Path("/opt/saintvision/repo"), "/opt/saintvision/venv/bin/python"
say = lambda *a: print(*a, flush=True); sha = lambda raw: hashlib.sha256(raw).hexdigest()
def ask(*a, good=True):
    r = sp.run(list(map(str, a)), capture_output=True, text=True)
    if good and r.returncode: say("FAIL", a[:6], r.stderr[-1500:]); raise SystemExit(1)
    return r.stdout.strip() if good else r
ident = lambda ref: ask("docker", "image", "inspect", "-f", "{{.Id}}", ref)
def go(name, good, *marks, values=(), put=(), t1=False, limit=600):
    old = BLOCKS[name]["text"]; raw = old
    for k, v in dict(put).items(): assert raw.count(k) == 1, (name, k); raw = raw.replace(k, v)
    BLOCKS[name]["text"] = raw
    try: text = block(name, values)
    finally: BLOCKS[name]["text"] = old
    with Terminal(cwd="/root") as t:
        t.helper("NB-T0")
        if t1: t.helper("NB-T1", {"후보 저장소 폴더": REPO, "최종 승인 SHA 40자": SHA, "비공개 작업 폴더": "/root/private"})
        code, out, _ = t.paste(text, limit=limit)
    if code != good or not all(m in out for m in marks): say("FAIL", name, "code", code, "wanted", good, marks, "\n" + out[-2500:]); raise SystemExit(1)
    say("OK", name, BLOCKS[name]["sha256"][:8], "code", code, *marks); return out
def product(text, *a):
    r = sp.run([VENV, "-B", "-c", "import sys; sys.path[:0]=['/opt/saintvision/repo/tools']\n" + text, *map(str, a)], capture_output=True, text=True, cwd=REPO)
    if r.returncode: say("FAIL product", r.stdout[-500:], r.stderr[-2000:]); raise SystemExit(1)
    return r.stdout.strip()
Path("/root/private").mkdir(mode=0o700, exist_ok=True)
store = json.loads(ask("docker", "info", "-f", "{{json .DriverStatus}}")); driver = ask("docker", "info", "-f", "{{.Driver}}"); new = ["driver-type", "io.containerd.snapshotter.v1"] in store
say("STORE", ask("docker", "version", "-f", "{{.Server.Version}}"), driver, "containerd" if new else "classic")
node, work = ident("localhost/sv-node-candidate:" + SHA), ident("localhost/sv-workload-candidate:" + SHA); files = [json.loads(Path(f"/srv/test/small/verdict/reviewed-{k}-linux-amd64/evidence.json").read_text("utf-8")) for k in ("node", "workload")]
for name, got, rec in (("node", node, files[0]), ("workload", work, files[1])): assert got == rec["manifest" if new else "imageId"], name; say("OK", name, "is numbered by its", "manifest" if new else "config")
v = {"승인된 노드 이미지의 sha256: ID": node, "새로 만들 보호 폴더의 절대 경로": "/root/argv"}; boxes = ask("docker", "ps", "-aq")
go("NB-148a", 0, "NODE_ARGV_READY", values=v); assert ask("docker", "ps", "-aq") == boxes
other = files[0]["imageId" if new else "manifest"]; r = ask("docker", "image", "inspect", "-f", "{{.Id}}", other, good=False); say("OTHER_NUMBER of the node image answers", r.returncode, r.stdout.strip()[:19])
go("NB-148a", 2, "이미지가 이 PC에 없습니다", values=dict(v, **{"승인된 노드 이미지의 sha256: ID": other, "새로 만들 보호 폴더의 절대 경로": "/root/argv-other"})); assert not Path("/root/argv-other").exists()
# what NB-150 calls to make the final container
c = Path("/srv/node-trial/config"); (c / "state/journal").mkdir(parents=True); os.chown(c / "state", 1000, 1000); os.chown(c / "state/journal", 1000, 1000)
cid = product("import node_host_container as n\nprint(n._create(name='trial-node',hostname='trial-node',config='/srv/node-trial/config',address='127.0.0.1',port=18444,reference=sys.argv[1],image=sys.argv[1],command=['--serve','--image',sys.argv[2]],previous=None,storage=None))", node, work)
assert ask("docker", "inspect", "-f", "{{.Image}}", cid) == node; ask("docker", "rm", cid); say("OK node_host_container.py makes the node container from both numbers")
def isolated(image): assert product("from pc3_restore import isolated\nwith isolated(sys.argv[1],20_000_000) as env: print('UP')", image).endswith("UP"); say("OK pc3_restore.py isolated() runs the DB image by its number")
if N == "3":
    P = "sv-field-trial"; pg = ident("postgres:16-alpine"); minio = next(d for d in ("coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629",)); web = ident("nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce")
    epoch = "3f1a2b4c-5d6e-4f70-8a91-b2c3d4e5f607"; old = [ask("docker", "create", "--name", f"old{i}", "--network", "none", "--entrypoint", "sleep", pg, "1") for i in range(7)]
    W = Path("/var/lib/sv-old-stack"); W.mkdir(mode=0o700); (W / "record").write_text("".join(f"{i}|{pg}|true|unless-stopped:0\n" for i in old) + f"MARK|0074_device_withdrawal {epoch}\n"); (W / "record").chmod(0o600)
    Path("/root/data").mkdir(mode=0o700); a = {"새 Compose 프로젝트 이름": P, "새로 만들 자료 폴더의 절대 경로. 부모는 root 소유 0700": "/root/data/new", "승인된 postgres:16-alpine 이미지의 sha256: ID": pg, "승인된 저장소 이미지. 저장소@sha256:64자": minio, "승인된 nginx 이미지의 sha256: ID. 적재됐는지만 봄": web,
         "새 DB 볼륨 이름": "trial-pg", "새 저장소 볼륨 이름": "trial-minio", "S4에서 만들 API 설정 볼륨 이름": "trial-api", "S4에서 만들 worker 설정 볼륨 이름": "trial-worker"}
    go("NB-231", 2, "승인된 이미지가 아니거나 없습니다", values=dict(a, **{"check 또는 up": "check", "승인된 postgres:16-alpine 이미지의 sha256: ID": "sha256:" + "12" * 32}), t1=True)
    go("NB-231", 0, "NEW_DATA_CAN_START", values=dict(a, **{"check 또는 up": "check"}), t1=True); go("NB-231", 0, "NEW_DATA_READY", values=dict(a, **{"check 또는 up": "up"}), t1=True)
    # what pc3-services.sh compares before NB-155 starts the servers
    box = ask("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={P}", "--filter", "label=com.docker.compose.service=minio"); assert ask("docker", "inspect", "-f", "{{.Image}}", box) == ident(minio) == ident("docker.io/" + minio); say("OK the running store carries the number of its repository digest, with and without docker.io")
    D = Path("/root/c19-inputs"); (D / "candidate").mkdir(parents=True, mode=0o700); D.chmod(0o700); (D / "site_inputs.py").write_bytes(Path("/srv/test/site_inputs.py").read_bytes()); (D / "site_inputs.py").chmod(0o600)
    env, data, compose = Path("/root/data/new/server.env"), Path("/root/data/new/data-services.json"), REPO / "docker-compose.prod.yml"; rows = json.loads(data.read_text()); images = {k: ident(f"{P}-{k}") for k in ("control-plane", "worker", "observer")}
    want = json.loads(Path("/srv/test/small/verdict/approved-backend/evidence.json").read_text("utf-8"))["manifest" if new else "imageId"]; assert set(images.values()) == {want}; say("OK the three server names carry the number of their", "manifest" if new else "config")
    card = dict(project=P, epoch=epoch, postgres=rows["postgres"]["image"], minio=rows["minio"]["image"], repoDigest=minio, candidate=dict(revision=SHA, images=images, configFiles=dict(compose=dict(path=str(compose), sha256=sha(compose.read_bytes())))))
    f = D / "candidate/card.json"; f.write_text(json.dumps(card)); f.chmod(0o600)
    go("NB-196", 0, "CHECKED candidate", t1=True, put={"CARD_SHA='' ENV_FILE='' ENV_SHA='' DATA_FILE='' DATA_SHA=''": f"CARD_SHA='{sha(f.read_bytes())}' ENV_FILE='{env}' ENV_SHA='{sha(env.read_bytes())}' DATA_FILE='{data}' DATA_SHA='{sha(data.read_bytes())}'"})
    # the product's way back names every image by its number, never by a tag
    y = Path("/root/by-number.yml"); y.write_text("services:\n" + "".join(f'  {k}:\n    image: "{i}"\n    network_mode: none\n    entrypoint: ["sleep", "300"]\n' for k, i in dict(images, postgres=pg).items())); c = ["docker", "compose", "--project-name", "by-number", "-f", y]; ask(*c, "up", "-d", "--no-build", "--pull=never", "--no-deps")
    for k, i in dict(images, postgres=pg).items(): assert ask("docker", "inspect", "-f", "{{.Image}} {{.State.Running}}", ask(*c, "ps", "-q", k)) == i + " true", k
    ask(*c, "down", "-t", "1"); say("OK Compose", ask("docker", "compose", "version", "--short"), "starts four services named by number only")
    assert re.fullmatch(r"3\.\d+\.\d+", ask("docker", "run", "--rm", "--pull=never", "--read-only", "--network", "none", "--entrypoint", "/usr/local/bin/python3", images["control-plane"], "-IBc", "import platform; print(platform.python_version())")); say("OK the server image runs by its number")
    isolated(pg)
else:
    digest = "sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"; k = ("NB-222의 DIGEST", "NB-222의 PACKAGE", "no 또는 yes")
    go("NB-223", 3, "PULL=yes", values=dict(zip(k, (digest, "16", "no")))); go("NB-223", 2, "PACKAGE" if new else "이미지를 하나로 정하지 못했습니다", values=dict(zip(k, (digest, "16", "yes"))))
    say("DIGEST_LIST", ask("docker", "image", "ls", "--digests", "--no-trunc", "--format", "{{.Digest}} {{.ID}}").count(digest), "with -a", ask("docker", "image", "ls", "-a", "--digests", "--no-trunc", "--format", "{{.Digest}} {{.ID}}").count(digest))
    pg = ident("postgres@" + digest); package = next(e[11:] for e in json.loads(ask("docker", "image", "inspect", "-f", "{{json .Config.Env}}", pg)) if e.startswith("PG_VERSION="))
    if new: out = go("NB-223", 0, "DB_IMAGE_READY", "POSTGRES " + pg, values=dict(zip(k, (digest, package, "no"))))
    isolated(pg)
    assert "@" + digest in ask("docker", "image", "inspect", "-f", "{{json .RepoDigests}}", pg)
    # as NB-164a, NB-164b and NB-178 do it: load the file, then ask for the approved number
    made = json.loads(Path("/srv/in/tools/made.json").read_text()); ids = lambda *a: set(ask("docker", "image", "ls", "-q", "--no-trunc", *a).split()); was, all_was = ids(), ids("-a")
    say("LOAD", ask("docker", "load", "-i", "/srv/in/tools/verify.tar")); r = ask("docker", "image", "inspect", "-f", "{{.Id}}", made["id"], good=False); same = r.stdout.strip() == made["id"]
    say("TOOLS_IMAGE built on", made["store"], "loaded on", "containerd" if new else "classic", "same number", same, "listed", len(ids() - was), "listed with -a", len(ids("-a") - all_was))
    assert same == (made["new"] == new)
    if same:
        assert "pg_restore (PostgreSQL) 16" in ask("docker", "run", "--rm", "--network=none", "--pull=never", "--entrypoint", "/bin/sh", made["id"], "-ec", "pg_restore --version"); say("OK the loaded tool image runs by the approved number")
say("NUMBERS_PASSED", "PC" + N, "containerd" if new else "classic")
