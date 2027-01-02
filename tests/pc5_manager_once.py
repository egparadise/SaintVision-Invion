"""TEST ONLY: check the inputs and the result of the single PC5 manager image build."""
import hashlib, json, os, re, subprocess, sys, tarfile
from pathlib import Path

REVISION = "825de23c349467ee959921bf426ded0194bdb7a8"
TREE = "74f674f16e04755f0efb6d9ed4965bee320fd149"
PACKAGE = "344347910215994fcd9432fc00066e5cc4a31bd76ff4d04f098b1ea72124d115"
TAG = "sv-pc5-manager:825de23c"
BRANCH = "refs/heads/ci/claude/c19-rehearsal-47"
BASES = ("docker:29-cli", "python:3.12-slim")


def need(ok, text):
    if not ok:
        raise SystemExit("STOP: " + text)


def run(*args, **kw):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, **kw).stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for part in iter(lambda: stream.read(1 << 20), b""):
            digest.update(part)
    return digest.hexdigest()


def once(trial):
    """The first push of a new branch, whose only change to the release is this workflow and this file."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text("utf8"))
    need(os.environ["GITHUB_EVENT_NAME"] == "push" and os.environ["GITHUB_REF"] == BRANCH == event["ref"], "another event or branch")
    need(event["created"] is True and event["before"] == "0" * 40, "the branch existed before this push")
    need(event["forced"] is False and event["deleted"] is False, "a forced or deleting push")
    need((os.environ["GITHUB_RUN_NUMBER"], os.environ["GITHUB_RUN_ATTEMPT"]) == ("1", "1"), "not the first run of this workflow")
    head = run("git", "-C", str(trial), "rev-list", "--parents", "-n", "1", "HEAD").decode().split()
    need(head == [os.environ["GITHUB_SHA"], REVISION] and event["after"] == head[0], "the release is not the only parent")
    changed = run("git", "-C", str(trial), "diff", "--no-renames", "--name-status", REVISION, "HEAD").decode().splitlines()
    need(sorted(changed) == ["A\t.github/workflows/pc5-manager-once-2.yml", "A\ttests/pc5_manager_once.py"], "another file changed")
    print("FIRST_AND_ONLY_BUILD", head[0])


def committed(product):
    """Bytes of every tracked file under tools/, equal to the working copy. The ignore file lets the whole folder in."""
    names = [n for n in run("git", "-C", str(product), "ls-tree", "-r", "--name-only", "-z", REVISION, "tools/").decode().split("\0") if n]
    blobs = {}
    for name in names:
        blob = run("git", "-C", str(product), "show", REVISION + ":" + name)
        need((product / name).read_bytes() == blob, "working copy differs from the commit: " + name)
        blobs[name.split("/", 1)[1]] = blob
    on_disk = {p.relative_to(product / "tools").as_posix() for p in (product / "tools").rglob("*") if p.is_symlink() or not p.is_dir()}
    need(on_disk == set(blobs), "a file that is not committed would enter the image")
    return blobs


def inputs(product):
    need(run("git", "-C", str(product), "rev-parse", "HEAD").decode().strip() == REVISION, "another commit")
    need(run("git", "-C", str(product), "rev-parse", "HEAD^{tree}").decode().strip() == TREE, "another tree")
    need(run("git", "-C", str(product), "status", "--porcelain", "--ignored") == b"", "uncommitted files")
    recipe = (product / "deploy/Dockerfile.pc5-manager").read_text("utf8")
    need(not re.search(r"(?im)^\s*ARG\b", recipe), "the recipe takes a build argument")
    need((product / "deploy/Dockerfile.pc5-manager.dockerignore").read_text("utf8").split() == ["**", "!tools/", "!tools/*.py"],
         "the allowed file list differs")
    # buildx reads this same folder; without config.json Docker adds no proxy build arguments.
    need(os.environ.get("DOCKER_CONFIG") and not (Path(os.environ["DOCKER_CONFIG"]) / "config.json").exists(),
         "a Docker client configuration is in use")
    print("INPUTS_COMMITTED_ONLY", len(committed(product)))


def package(archive, folder):
    need(file_sha(archive) == PACKAGE, "renewal package hash differs")
    with tarfile.open(archive) as tar:
        inside = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
    disk = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    need(disk == inside, "the unpacked package differs from its archive")
    print("PACKAGE_MATCHES", len(inside))
    return inside


def expected(product, folder):
    parts = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    want = {"worker/" + n[len("deploy/lan/"):]: b for n, b in parts.items() if n.startswith("deploy/lan/")}
    want["tools/peer_policy_phase.py"] = parts["deploy/lan/peer_policy_phase.py"]
    want.update({"tools/" + n: b for n, b in committed(product).items()})
    return want


def bases():
    return {b: re.search(r"(?m)^Digest:\s+(sha256:[0-9a-f]{64})$",
                         run("docker", "buildx", "imagetools", "inspect", b).decode())[1] for b in BASES}


def identity(path):
    """Config, manifest and outermost digests in the archive, each recomputed from its bytes."""
    with tarfile.open(path) as tar:
        def blob(digest, parse=True):
            total = hashlib.sha256()
            with tar.extractfile("blobs/sha256/" + digest.split(":")[1]) as stream:
                data = stream.read() if parse else b""
                total.update(data)
                for part in iter(lambda: stream.read(1 << 20), b""):
                    total.update(part)
            need("sha256:" + total.hexdigest() == digest, "archive bytes differ from " + digest)
            return json.loads(data) if parse else None
        entry, = json.load(tar.extractfile("manifest.json"))
        need(entry["RepoTags"] == [TAG], "unexpected tag in the archive")
        top, = json.load(tar.extractfile("index.json"))["manifests"]
        outer = digest = top["digest"]
        body = blob(digest)
        if "manifests" in body:  # An index, for example with build records beside the image.
            digest, = [m["digest"] for m in body["manifests"] if m.get("platform", {}).get("architecture") == "amd64"]
            body = blob(digest)
        config = body["config"]["digest"]
        need(len(blob(config)["rootfs"]["diff_ids"]) == len(body["layers"]), "layer count differs")
        for layer in body["layers"]:
            blob(layer["digest"], parse=False)
        need(entry["Config"] == "blobs/sha256/" + config.split(":")[1], "manifest names another config")
    return config, digest, outer


def record(product, folder, log, before, output):
    before = json.loads(before.read_text("utf8"))
    need(bases() == before, "a base image tag moved during the build")
    text = log.read_text("utf8", errors="replace")
    for name, digest in before.items():
        seen = set(re.findall(re.escape(name) + r"@(sha256:[0-9a-f]{64})", text))
        need(seen == {digest}, f"the build used another {name}: {sorted(seen)}")
    need(run("docker", "image", "ls", "-q", TAG) == b"", "the archive tag already exists")
    run("docker", "tag", "sv-pc5-manager:local", TAG)
    image, = json.loads(run("docker", "image", "inspect", TAG))
    need((image["Os"], image["Architecture"]) == ("linux", "amd64"), "another platform")
    need(image["Config"]["Entrypoint"] == ["/usr/local/bin/python", "-B", "/opt/saintvision/tools/pc5_linux.py"], "another entrypoint")
    names = {e.split("=", 1)[0] for e in image["Config"]["Env"]}
    need(names == {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH"} or
         names == {"PATH", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH"},
         "an unexpected environment name: " + ", ".join(sorted(names)))
    want, have, box = expected(product, folder), {}, run("docker", "create", "--network", "none", TAG).decode().strip()
    try:
        with subprocess.Popen(["docker", "export", box], stdout=subprocess.PIPE) as stream:
            with tarfile.open(fileobj=stream.stdout, mode="r|") as tar:
                for m in tar:
                    if m.name.startswith("opt/saintvision/") and not m.isdir():
                        need(m.isfile(), "not a plain file: " + m.name)
                        have[m.name[len("opt/saintvision/"):]] = tar.extractfile(m).read()
            while stream.stdout.read(1 << 20):
                pass
        need(stream.returncode == 0, "export failed")
    finally:
        run("docker", "rm", box)
    wrong = sorted(k for k in have.keys() | want.keys() if have.get(k) != want.get(k))
    need(not wrong, f"{len(wrong)} image files differ: " + ", ".join(wrong))
    shell = ("docker", "run", "--rm", "--network", "none", "--entrypoint")
    output.mkdir()
    run("docker", "save", "-o", str(output / "pc5-manager.tar"), TAG)
    config, manifest, outer = identity(output / "pc5-manager.tar")
    need(image["Id"] in (config, outer), "the saved image is another image")
    evidence = {
        "schemaVersion": "1.0.0", "status": "TEST_ONLY_UNTIL_BOTH_LOADS_PASS", "codeSHA": REVISION, "image": "pc5-manager", "platform": "linux/amd64", "tag": TAG,
        "tarSHA256": file_sha(output / "pc5-manager.tar"), "tarBytes": (output / "pc5-manager.tar").stat().st_size,
        "configID": config, "manifestDigest": manifest, "containerdStoreID": outer, "buildEngineID": image["Id"], "baseDigests": before,
        "renewalPackageSHA256": PACKAGE, "dockerfileSHA256": file_sha(product / "deploy/Dockerfile.pc5-manager"),
        "runId": int(os.environ["GITHUB_RUN_ID"]), "runAttempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
        "testCommit": os.environ["GITHUB_SHA"], "filesCompared": len(want),
        "files": {n: sha(b) for n, b in sorted(want.items())},
        "debian": run(*shell, "dpkg-query", TAG, "-W", "-f", "${Package} ${Version}\\n").decode().split("\n")[:-1],
        "python": run(*shell, "python", TAG, "-m", "pip", "freeze", "--all").decode().split("\n")[:-1],
        "dockerCLI": run(*shell, "docker", TAG, "--version").decode().strip()}
    (output / "evidence.json").write_text(json.dumps(evidence, indent=1) + "\n", "utf8", newline="\n")
    print("MANAGER_IMAGE_RECORDED", evidence["tarSHA256"], config, outer, "files", len(want))


def loaded(folder, store):
    evidence = json.loads((folder / "evidence.json").read_text("utf8"))
    tar = folder / "pc5-manager.tar"
    need(file_sha(tar) == evidence["tarSHA256"], "the archive hash differs")
    need(identity(tar) == (evidence["configID"], evidence["manifestDigest"], evidence["containerdStoreID"]), "the archive identity differs")
    status = run("docker", "info", "-f", "{{json .DriverStatus}}").decode()
    need(("io.containerd.snapshotter" in status) == (store == "containerd"), "another image store: " + status)
    need(run("docker", "image", "ls", "-q", TAG) == b"", "the tag exists before loading")
    run("docker", "load", "-i", str(tar))
    got = run("docker", "image", "inspect", TAG, "-f", "{{.Id}}").decode().strip()
    need(got == evidence["containerdStoreID" if store == "containerd" else "configID"], "unexpected ID " + got)
    # The same file list, read by the loaded image itself without network or Docker access.
    code = ("import hashlib,json,pathlib;r=pathlib.Path('/opt/saintvision');"
            "print(json.dumps({p.relative_to(r).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in r.rglob('*') if p.is_file()}))")
    files = json.loads(run("docker", "run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "python", got, "-B", "-c", code))
    need(files == evidence["files"], "files differ after loading")
    print("MANAGER_IMAGE_LOADED", store, got, "files", len(files))


if __name__ == "__main__":
    step, rest = sys.argv[1], [Path(a) for a in sys.argv[2:]]
    if step == "bases":
        rest[0].write_text(json.dumps(bases()), "utf8")
    elif step == "loaded":
        loaded(rest[0], sys.argv[3])
    else:
        {"once": once, "inputs": inputs, "package": package, "record": record}[step](*rest)
