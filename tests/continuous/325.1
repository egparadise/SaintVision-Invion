( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
OUT='<NB-231의 새 자료 폴더>'
DATA_SHA='<NB-231이 낸 data-services.json의 SHA256>'
IMAGE_PIN='<NB-255에 적은 PC3 approval.json의 SHA-256>'
FROM='<옮겨 온 images.json과 reviewed-… 폴더 두 개가 든 폴더의 절대 경로>'
IMAGES_SHA='<정식 판정 보고에 적힌 images.json의 SHA-256>'
filled "$OUT" "$DATA_SHA" "$IMAGE_PIN" "$FROM" "$IMAGES_SHA"
[[ $OUT = /* && $FROM = /* && $DATA_SHA =~ ^[0-9a-f]{64}$ && $IMAGE_PIN =~ ^[0-9a-f]{64}$ && $IMAGES_SHA =~ ^[0-9a-f]{64}$ && ${APPROVED_SHA:?} = 825de23c349467ee959921bf426ded0194bdb7a8 ]] || { echo '중단: 폴더, 해시, 승인 커밋을 확인하세요' >&2; exit 2; }
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$OUT" "$DATA_SHA" "$IMAGE_PIN" "$FROM" "$IMAGES_SHA" "$APPROVED_SHA" "${REPO:?}" <<'PY'
import hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path


def need(ok, why):
    if not ok:
        raise SystemExit("중단: " + why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def above(path):
    need(path.is_absolute() and ".." not in path.parts, "절대 경로가 아닙니다: " + str(path))
    for up in path.parents:
        s = up.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "위의 폴더가 링크이거나 다른 계정이 바꿀 수 있습니다: " + str(up))


def safe(path, folder=False, mode=None, uid=0):
    above(path)
    s = path.lstat()
    want = mode or (0o40700 if folder else 0o100600)
    need((s.st_mode, s.st_uid) == (want, uid) and (folder or s.st_nlink == 1), "소유자나 권한이 정한 것과 다릅니다. 고치지 말고 알립니다: " + str(path))


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def make(folder, names=None):
    """A folder that is already there is used only as it is. With names, nothing else may be in it."""
    above(folder)
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o700)
        sync(folder.parent)
    safe(folder, True)
    if names is not None:
        more = {p.name for p in folder.iterdir()} - set(names)
        need(not more, "모르는 것이 있습니다. 지우지 말고 알립니다: " + str(folder / min(more, default="")))


def agree(files, mode=0o100600):
    """Look at every place first, so that a refusal changes nothing."""
    for path, data in files.items():
        if os.path.lexists(path):
            safe(path, mode=mode)
            need(path.read_bytes() == data, "내용이 다른 파일이 이미 있습니다. 지우지 말고 알립니다: " + str(path))


def place(files, mode=0o100600):
    """The file gets its name only when it is whole, and never over another one. A cut leaves nothing behind."""
    agree(files, mode)
    for path, data in files.items():
        if not os.path.lexists(path):
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=parent)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fchmod(fd, stat.S_IMODE(mode))
                    os.fsync(fd)
                    # With dst_dir_fd Python calls linkat and follows the link to the open file.
                    os.link(f"/proc/self/fd/{fd}", path.name, dst_dir_fd=parent, follow_symlinks=True)
            finally:
                os.close(parent)
        agree({path: data}, mode)
        sync(path.parent)


def take(path, limit, pin=None):
    """Read a carried file once. Only the bytes that were checked are used afterwards."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        need(stat.S_ISREG(os.fstat(fd).st_mode), "보통 파일이 아닙니다: " + str(path))
        data = f.read(limit + 1)
    need(0 < len(data) <= limit, "비었거나 너무 큰 파일입니다: " + str(path))
    need(pin is None or sha(data) == pin, "해시가 승인한 값과 다릅니다: " + str(path))
    return data


def docker(*args, text=None):
    done = subprocess.run(["docker", *args], input=text, stdin=subprocess.DEVNULL if text is None else None, capture_output=True, timeout=60, text=True)
    need(done.returncode == 0, "Docker가 대답하지 않거나 없는 대상입니다: " + " ".join(args[:2]))
    return done.stdout.strip()


def say(**values):
    for k, v in values.items():
        print(f"{k}='{v}'")

out, data_pin, image_pin, source, index_pin, revision, repo = sys.argv[1:]
TOOLS = Path("/root/c19-inputs")
CARD, IMAGES = TOOLS / "candidate", TOOLS / "images"
COMPOSE = Path("/opt/saintvision/repo/docker-compose.prod.yml")
COMPOSE_SHA = "002c60194289dd81ef4a41737acfaae8ccdf174f5ce4cf540ebcd357bc0926d5"
SITE_SHA = "b8936e91048dec9b3153b70a235e93ad6b71d808e3944357b24dc01599bef964"
LABELS = ("reviewed-node-linux-amd64", "reviewed-workload-linux-amd64")


def unique(pairs):
    d = dict(pairs)
    need(len(d) == len(pairs), "같은 이름이 두 번 나오는 JSON입니다")
    return d


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def image(ref):
    return json.loads(docker("image", "inspect", ref))[0]


def card():
    """Every value comes from NB-231, NB-255 and the running database. Nothing is typed."""
    home = Path(out)
    safe(home, True)
    env_file, data_file, approval = home / "server.env", home / "data-services.json", Path("/root/sv-images/approval.json")
    for path in (env_file, data_file, approval):
        safe(path)
    raw = data_file.read_bytes()
    need(sha(raw) == data_pin, "data-services.json이 승인한 것이 아닙니다")
    data, env = parse(raw), env_file.read_bytes()
    field = unique([line.partition("=")[::2] for line in env.decode().splitlines()])
    project, epoch, minio = (field[k] for k in ("INV_RELEASE_COMPOSE_PROJECT", "INV_RECOVERY_EPOCH", "INV_MINIO_IMAGE"))
    need(project == data["project"], "server.env가 같은 자료의 것이 아닙니다")
    raw = approval.read_bytes()
    need(sha(raw) == image_pin, "approval.json이 NB-255에서 승인한 것이 아닙니다")
    signed = parse(raw)
    need((signed["revision"], signed["project"], signed["backend"]["revision"]) == (revision, project, revision), "approval.json이 이 커밋이나 프로젝트의 것이 아닙니다")
    images = {}
    for role in ("control-plane", "worker", "observer"):
        row = image(project + "-" + role)
        need(row["Id"] in (signed["backend"]["imageId"], signed["backend"]["manifest"]) and row["Config"]["Labels"]["org.opencontainers.image.revision"] == revision, "NB-255가 승인한 이미지가 아닙니다: " + role)
        images[role] = row["Id"]
    need(image("postgres:16-alpine")["Id"] == data["postgres"]["image"] and image(minio)["Id"] == data["minio"]["image"], "DB나 저장소의 이미지가 NB-231 때와 다릅니다")
    for name in ("postgres", "minio"):
        need(docker("inspect", "--type", "container", "-f", "{{.Id}} {{.Image}} {{.State.Running}}", "saintvision-" + name) == f"{data[name]['container']} {data[name]['image']} true", "켜진 컨테이너가 NB-231 때와 다릅니다: " + name)
    live = docker("exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "saintvision-postgres", "psql", "-XAtw", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "saintvision", "-c", "SELECT epoch FROM inv.control_epoch")
    need(live == epoch, "DB의 복구 세대가 server.env와 다르거나 하나가 아닙니다")
    need(Path(repo) == COMPOSE.parent and sha(COMPOSE.read_bytes()) == COMPOSE_SHA, "배포 파일이 승인한 것이 아닙니다: " + str(COMPOSE))
    body = dict(project=project, epoch=epoch, postgres=data["postgres"]["image"], minio=data["minio"]["image"], repoDigest=minio,
                candidate=dict(revision=revision, images=images, configFiles=dict(compose=dict(path=str(COMPOSE), sha256=COMPOSE_SHA))))
    return (json.dumps(body, indent=1, sort_keys=True) + "\n").encode(), dict(ENV_FILE=env_file, ENV_SHA=sha(env), DATA_FILE=data_file, DATA_SHA=data_pin)


def evidence():
    raw = take(Path(source) / "images.json", 1 << 20, index_pin)
    index, files = parse(raw), {IMAGES / "images.json": raw}
    need(index["sha"] == revision, "images.json이 이 커밋의 것이 아닙니다")
    for label in LABELS:
        files[IMAGES / label / "evidence.json"] = take(Path(source) / label / "evidence.json", 1 << 20, index[label]["evidenceSHA256"])
    return files, index[LABELS[1]]


def main():
    os.umask(0o077)
    need(os.path.lexists(TOOLS / "site_inputs.py"), "site_inputs.py가 없습니다. 먼저 NB-313을 붙입니다")
    safe(TOOLS, True)
    safe(TOOLS / "site_inputs.py")
    need(sha((TOOLS / "site_inputs.py").read_bytes()) == SITE_SHA, "site_inputs.py가 승인한 것이 아닙니다")
    made = os.path.lexists(CARD / "candidate.json")
    data, used = card()
    files, workload = evidence()
    for folder, names in ((CARD, ("card.json", "candidate.json")), (IMAGES, ("images.json", *LABELS)), *((IMAGES / n, ("evidence.json",)) for n in LABELS)):
        if os.path.lexists(folder):
            make(folder, names)
    files[CARD / "card.json"] = data
    agree(files)
    sys.path[:0] = [str(TOOLS), repo + "/tools"]
    if made:  # only what the approved tool makes of this very card counts as NB-196's result
        need(os.path.lexists(CARD / "card.json"), "card.json 없이 candidate.json만 있습니다. 지우지 말고 알립니다")
        import site_inputs
        safe(CARD / "candidate.json")
        try:
            right = site_inputs.render(parse(data), "candidate", site_inputs.rm.CANDIDATE, "0091_single_operator_approval")
        except ValueError:
            right = None
        need((CARD / "candidate.json").read_bytes() == right, "candidate.json이 지금 카드의 결과가 아닙니다. NB-196을 마친 것으로 보지 않습니다. 지우지 말고 알립니다")
    for folder in (CARD, IMAGES, *(IMAGES / n for n in LABELS)):
        make(folder)
    place(files)
    import founding_execution
    founding_execution.release(IMAGES, revision, index_pin)  # the same check NB-197 and NB-159 make
    print(f"--- {CARD / 'card.json'}")
    print(data.decode(), end="")
    say(CARD_SHA=sha(data), **used)
    say(IMAGES=IMAGES, IMAGES_SHA=index_pin)
    print("WORKLOAD imageId", workload["imageId"])
    print("WORKLOAD manifest", workload["manifest"])
    if made:
        print("CANDIDATE_ALREADY_MADE", sha((CARD / "candidate.json").read_bytes()), "이 카드의 결과와 같습니다. NB-196은 다시 붙이지 않습니다")
    print("RELEASE_INPUTS_READY", CARD, IMAGES)


try:
    main()
except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
    raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
