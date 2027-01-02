"""Private PC3 preparation. No credentials or DB access. Run via the reviewed instructions."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

ROOT = Path("/opt/saintvision/repo")
sys.path.insert(0, str(ROOT / "tools"))
import founding_execution as fe
import role_release_manifest as rm
from node_workspace_profile_digest import check_installed


def need(ok):
    if not ok:
        raise ValueError("input differs")


def fixed(x, size=64):
    need(re.fullmatch("[0-9a-f]{%d}" % size, x) and len(set(x)) > 1)
    return x


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def private(path):
    fe.secure(path)
    need(path.is_dir() and path.stat().st_mode & 0o777 == 0o700)
    return path


def put(path, raw):
    private(path.parent)
    with path.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    need(fe.load(path, True) == raw)
    print(path.name, sha(raw))


def manifest(card):
    fields = {"project", "epoch", "postgres", "minio", "repoDigest", "legacy", "candidate"}
    need(set(card) == fields and re.fullmatch("[a-z0-9][a-z0-9_-]*", card["project"]))
    need(card["legacy"]["revision"] != card["candidate"]["revision"])
    for name, roles, version in (("legacy", rm.LEGACY, "0074_device_withdrawal"),
                                  ("candidate", rm.CANDIDATE, "0091_single_operator_approval")):
        row = card[name]
        need(set(row) == {"revision", "images", "configFiles"} and
             set(row["images"]) == roles - {"postgres", "minio"} and row["configFiles"])
        for entry in row["configFiles"].values():
            need(sha(fe.load(Path(entry["path"]))) == fixed(entry["sha256"]))
        images = dict(row["images"], postgres=card["postgres"], minio=card["minio"])
        services = {key: dict(container="saintvision-"+key, imageId=value) for key, value in images.items()}
        services["minio"].update(external=True, repoDigest=card["repoDigest"])
        result = rm._validate(dict(schemaVersion=rm.SCHEMA, sourceSha=fixed(row["revision"], 40),
                              composeProject=card["project"], alembicVersion=version, controlEpoch=card["epoch"],
                              services=services, configFiles=row["configFiles"]))
        yield name, (json.dumps(result, sort_keys=True, separators=(",", ":"))+"\n").encode()


def pair(folder, pin, revision):
    root = private(Path(folder))
    raw = fe.load(root/"card.json", True)
    need(sha(raw) == fixed(pin))
    card = fe.parse(raw)
    need(card["candidate"]["revision"] == revision)
    results = list(manifest(card))
    for name, data in results:
        put(root/(name+".json"), data)


def profile(step, state, images, revision, image_pin, selected, *extra):
    info = fe.parse(fe.load(Path(state)/"private-state.json", True))
    tenant, epoch = info["tenantId"], info["epoch"]
    need(all(str(UUID(x)) == x for x in (tenant, epoch)))
    _, workload = fe.release(Path(images), revision, fixed(image_pin))
    template = fe.candidate(revision)
    need(selected in (workload["imageId"], workload["manifest"]))
    target = dict(template, images=[selected])
    digest = fe.fingerprint(dict(default=target, destinations=[target]*4))
    need(fe.approved_profile(template, workload, digest) == target)
    print(tenant, epoch, target["version"], selected, digest)
    if step == "preview":
        need(not extra)
        return
    need(extra[:3] == (tenant, epoch, digest))
    folder = fe.secure(fe.TRUST)
    for name in ("workspace-profiles", tenant, epoch):
        folder = folder/name
        if step == "install":
            folder.mkdir(exist_ok=True, mode=0o700)
        private(folder)
    base = folder/"baseline.sha256"
    if step == "install" and not base.exists():
        need(len(extra) == 3)
        put(base, (digest+"\n").encode())
    need(fe.load(base, True).decode().strip() == digest)
    if step == "install":
        need(len(extra) == 3)
        return
    need(step == "source")
    _, _, _, directory, api_pin, worker_pin, bindings, bindings_pin, old = extra
    home = private(Path(directory))
    api = home/"api.json"
    raw = fe.load(api, True)
    worker = fe.load(home/"worker.json", True)
    data = fe.load(Path(bindings), True)
    need([sha(raw), sha(worker), sha(data)] == list(map(fixed, (api_pin, worker_pin, bindings_pin))))
    given = fe.parse(data)
    need((given["tenant"], given["epoch"]) == (tenant, epoch))
    targets = fe.verify_settings(fe.parse(raw), fe.parse(worker), tenant, given["bindings"])
    need(all(t["profile"] == target for t in targets))
    pointer = folder/"source.path"
    value = (str(api)+"\n").encode()
    need("\n" not in str(api) and "\r" not in str(api) and str(api).strip() == str(api))
    if old == "absent":
        put(pointer, value)
    else:
        need(sha(fe.load(pointer, True)) == fixed(old))
        if fe.load(pointer, True) != value:
            pending = folder/"source.path.pending"
            put(pending, value)
            need(sha(fe.load(pointer, True)) == old)
            os.replace(pending, pointer)
    need(fe.load(pointer, True) == value)
    check_installed(fe.TRUST, tenant, epoch, protect=fe.secure)
    print("SOURCE_OK", sha(value))


def main(step, revision, *args):
    import fcntl
    need(os.geteuid() == 0 and fe.ROOT == ROOT)
    os.umask(0o077)
    fe.secure(ROOT)
    fe.candidate(fixed(revision, 40))
    lock = os.open(ROOT, os.O_DIRECTORY | os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if step == "pair":
        pair(*args, revision)
    else:
        state, images, pin, selected, *extra = args
        profile(step, state, images, revision, pin, selected, *extra)
    print("CHECKED", step)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        sys.exit("STOP "+type(exc).__name__)
