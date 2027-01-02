"""Private PC3 preparation. Four-place publication reads the pinned installation ledger. Run via the reviewed instructions."""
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
        yield name, render(card, name, roles, version)


def render(card, name, roles, version):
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
    return (json.dumps(result, sort_keys=True, separators=(",", ":"))+"\n").encode()
def candidate(folder, pin, env_path, env_pin, record_path, record_pin, revision):
    import subprocess
    root = private(Path(folder))
    need(set(root.iterdir()) == {root / "card.json"})
    raw = fe.load(root / "card.json", True)
    need(sha(raw) == fixed(pin))
    card = fe.parse(raw)
    need(set(card) == {"project", "epoch", "postgres", "minio", "repoDigest", "candidate"})
    need(re.fullmatch("[a-z0-9][a-z0-9_-]*", card["project"]))
    row = card["candidate"]
    need(row["revision"] == revision and "compose" in row["configFiles"])
    need(row["configFiles"]["compose"]["path"] == str(ROOT / "docker-compose.prod.yml"))
    data = render(card, "candidate", rm.CANDIDATE, "0091_single_operator_approval")
    env = fe.load(Path(env_path), True)
    record = fe.load(Path(record_path), True)
    need(sha(env) == fixed(env_pin) and sha(record) == fixed(record_pin))
    seen, values = set(), {}
    for line in env.decode().splitlines():
        key, sep, value = line.partition("=")
        need(sep and re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", key) and key not in seen)
        seen.add(key)
        if key in ("INV_RELEASE_COMPOSE_PROJECT", "INV_MINIO_IMAGE"):
            values[key] = value
    proof = fe.parse(record)
    need(set(proof) == {"schemaVersion", "project", "postgres", "minio"})
    need(type(proof["schemaVersion"]) is int and proof["schemaVersion"] == 1)
    need(values["INV_RELEASE_COMPOSE_PROJECT"] == proof["project"] == card["project"])
    need(values["INV_MINIO_IMAGE"] == card["repoDigest"])

    def inspect(kind, ref, form):
        out = subprocess.run(["docker", kind, "inspect", "--format", form, "--", ref],
                             check=True, capture_output=True, text=True, timeout=15).stdout
        line, = out.splitlines()
        return line

    for name, service in fe.parse(data)["services"].items():
        expected = service["imageId"]
        ref = {"postgres": "postgres:16-alpine", "minio": card["repoDigest"]}.get(name, card["project"]+"-"+name)
        need(inspect("image", ref, "{{.Id}}") == expected)
        if name in rm.PRODUCT:
            label = '{{index .Config.Labels "org.opencontainers.image.revision"}}'
            need(inspect("image", expected, label) == revision)
        else:
            item = proof[name]
            need(set(item) == {"image", "container", "startedAt", "volume"})
            need(item["image"] == expected and re.fullmatch("[a-f0-9]{64}", item["container"]))
            need(item["volume"] and item["startedAt"])
            container = service["container"]
            form = "{{.Id}} {{.State.StartedAt}} {{json .Mounts}}"
            first = inspect("container", container, form)
            cid, started, mounts = first.split(" ", 2)
            need(cid == item["container"] and started == item["startedAt"])
            dest = "/data" if name == "minio" else "/var/lib/postgresql/data"
            mount, = [m for m in json.loads(mounts) if m["Destination"] == dest]
            need(mount["Type"] == "volume" and mount["Name"] == item["volume"])
            live = rm._container(container)
            need(live["observed"] and live["running"] and live["imageId"] == expected
                 and live["composeProject"] == card["project"])
            if name == "postgres":
                need(live["revision"] in (None, revision))
            need(first == inspect("container", container, form))
    need(rm._external_matches(card["minio"], card["repoDigest"]))
    put(root / "candidate.json", data)


def pair(folder, pin, revision):
    root = private(Path(folder))
    raw = fe.load(root/"card.json", True)
    need(sha(raw) == fixed(pin))
    card = fe.parse(raw)
    need(card["candidate"]["revision"] == revision)
    results = list(manifest(card))
    for name, data in results:
        put(root/(name+".json"), data)


def four_projection(api, worker, tenant, wanted, target, live):
    """Reduce only the ordered, approved five-place projection."""
    need(api["identity"]["tenant_id"] == worker["tenantId"] == tenant)
    need(set(wanted) == set(fe.SLOTS))
    order = [wanted[k] for k in fe.SLOTS if wanted[k]["nodeId"] in live]
    need(len(live) == len(order) == 4 and {r["nodeId"] for r in order} == live)
    space = api["workspace"]
    rows = [space, *space["destinations"]]
    need(len(rows) == 4)
    for row, expected in zip(rows, order):
        need(all(row[k] == v for k, v in expected.items()) and row["profile"] == target)
        fe.same_setting("profileVersion", row["profile"]["version"], worker["renewal"]["profileVersions"])
        fe.same_setting("policyVersion", row["policyVersion"], worker["renewal"]["policyVersions"])
    return fe.fingerprint(dict(default=order[0]["profile"], destinations=[r["profile"] for r in order[1:]]))


def publish_four(folder, state, given, target, api, worker, old, digest, executable, raw):
    from build_normal_renewal_pilot import RESULT
    from node_renewal_survivors import history, validate_inventory
    root = fe.secure(Path(fe.load(fe.TRUST/"renewal-package").decode().strip()))
    script = root/"tools/lan_pilot.py"
    need(sha(fe.load(script)) == RESULT)
    sys.path.insert(0, str(script.parent))
    import lan_pilot as pilot
    need(Path(pilot.__file__) == script)
    need(state == Path(fe.load(fe.TRUST/"layout-state").decode().strip()))
    tenant, epoch = given["tenant"], given["epoch"]
    wanted = given["bindings"]
    # Preserve the original five-place source. Verify it with the product as well.
    need(check_installed(fe.TRUST, tenant, epoch, protect=fe.secure) == digest)
    original = Path(fe.load(folder/"source.path", True).decode().strip())
    prior = fe.verify_settings(fe.parse(fe.load(original, True)),
                               fe.parse(fe.load(original.parent/"worker.json", True)), tenant, wanted)
    need(all(row["profile"] == target for row in prior))
    with pilot.leaf_writer(state/"leaf-rotation.lock"):
        info = pilot.load(state)
        need((info["tenantId"], info["epoch"], info["origin"]) == (tenant, epoch, "fleet-founding"))
        with pilot.psycopg.connect(info["adminDSN"], connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            records = history(conn, info)
            need(len(records) == 1 and all(v[2] is not None for v in records.values()))
            live = set(validate_inventory(conn, pilot, state, info, records))
            need(len(live) == 4 and not live.intersection(records))
            scope = tenant + "/" + epoch
            rows = conn.execute("""SELECT m.slot, m.node_id, m.executable_digest, c.enabled,
                        m.endpoint=c.endpoint AND c.certificate_not_after>clock_timestamp()
                    FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING(operation,scope)
                    JOIN sv_transition.founding_members m USING(operation,scope)
                    JOIN inv.node_channels c ON c.node_id=m.node_id AND c.tenant_id=%s AND c.recovery_epoch=%s
                    WHERE o.scope=%s AND o.operation=%s AND o.digest=%s AND o.phase='complete'
                    AND NOT EXISTS(SELECT FROM sv_transition.operations WHERE predecessor=o.operation)
                    ORDER BY m.slot FOR SHARE OF c NOWAIT""",
                    (tenant, epoch, scope, info["operation"], info["approvalDigest"])).fetchall()
            need(tuple(r[0] for r in rows) == fe.SLOTS and {r[1] for r in rows} == live | set(records))
            need({r[0]: dict(nodeId=r[1], resources={k: fe.resource_id(scope, r[1], k)
                  for k in ("cpu", "memory")}, profile=target) for r in rows} == wanted)
            need(all(binary == executable and enabled == (node in live) and (not enabled or valid)
                     for slot, node, binary, enabled, valid in rows))
            reduced = four_projection(fe.parse(raw), worker, tenant, wanted, target, live)
            trust = fe.TRUST/"remaining-four"
            dest = fe.TRUST
            for name in ("remaining-four", "workspace-profiles", tenant, epoch):
                dest = dest/name
                dest.mkdir(mode=0o700, exist_ok=True)
                private(dest)
            base = dest/"baseline.sha256"
            if not base.exists():
                need(old == "absent" and not (dest/"source.path").exists())
                put(base, (reduced+"\n").encode())
            need(fe.load(base, True) == (reduced+"\n").encode())
            need(fe.load(api, True) == raw and fe.parse(fe.load(api.parent/"worker.json", True)) == worker)
            publish_source(dest, api, old, trust, tenant, epoch)
            conn.rollback()
    print("FOUR_SOURCE_OK", reduced)


def profile(step, state, images, revision, image_pin, selected, *extra):
    info = fe.parse(fe.load(Path(state)/"private-state.json", True))
    tenant, epoch = info["tenantId"], info["epoch"]
    need(all(str(UUID(x)) == x for x in (tenant, epoch)))
    node_image, workload = fe.release(Path(images), revision, fixed(image_pin))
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
    config = fe.parse(raw)
    if len(config["workspace"]["destinations"]) == 3:
        return publish_four(folder, Path(state), given, target, api, fe.parse(worker), old, digest,
                            node_image["executable"], raw)
    need(not any(row.get("credentialRevoked") for row in info["nodes"]))
    targets = fe.verify_settings(config, fe.parse(worker), tenant, given["bindings"])
    need(all(t["profile"] == target for t in targets))
    publish_source(folder, api, old, fe.TRUST, tenant, epoch)


def publish_source(folder, api, old, trust, tenant, epoch):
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
    check_installed(trust, tenant, epoch, protect=fe.secure)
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
    elif step == "candidate":
        candidate(*args, revision)
    else:
        state, images, pin, selected, *extra = args
        profile(step, state, images, revision, pin, selected, *extra)
    print("CHECKED", step)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        sys.exit("STOP "+type(exc).__name__)
