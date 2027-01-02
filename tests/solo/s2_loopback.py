"""S2 PC5 loopback registration. Linux, Python 3.9+, standard library."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

OLD = "https://portal.sv.lan"
ORIGIN = "https://127.0.0.1:18443"
LOGOUT = "post.logout.redirect.uris"
PORTAL = "sv-portal"
APPROVAL = "sv-approval"


def require(ok):
    if not ok:
        raise ValueError("S2 check failed at " + str(sys._getframe(1).f_lineno))


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def get_client(read, name, absent=False):
    rows = read("clients", "-q", "clientId=" + name)
    if absent and rows == []:
        return None
    require(isinstance(rows, list) and len(rows) == 1)
    client, = rows
    require(client["clientId"] == name and re.fullmatch("[a-fA-F0-9-]{36}", client["id"]))
    require(client["protocol"] == "openid-connect" and client["publicClient"] is True
            and client["standardFlowEnabled"] is True and type(client["enabled"]) is bool
            and client["attributes"]["pkce.code.challenge.method"] == "S256")
    if name == APPROVAL:
        require(client["redirectUris"] == [ORIGIN + "/approval-callback"]
                and client["webOrigins"] == [ORIGIN] and not client["attributes"].get(LOGOUT))
    else:
        require(client["enabled"])
    return client


def subset(client):
    return {key: client[key] for key in ("redirectUris", "webOrigins", "attributes")}


def extend(before):
    require(before["redirectUris"] in ([OLD + "/*"], [OLD + "/callback"]))
    require(before["webOrigins"] == [OLD])
    def add(items, allowed, value):
        require(type(items) is list and len(items) == len(set(items)) and set(items) <= allowed | {value})
        require(value not in items)
        return items + [value]
    attrs = dict(before["attributes"])
    values = attrs[LOGOUT].split("##") if LOGOUT in attrs else []
    attrs[LOGOUT] = "##".join(add(values, {OLD, OLD + "/"}, ORIGIN))
    return dict(redirectUris=add(before["redirectUris"], {OLD + "/*", OLD + "/callback"}, ORIGIN + "/callback"),
                webOrigins=add(before["webOrigins"], {OLD}, ORIGIN), attributes=attrs)


def normalized(data):
    return dict(data, redirectUris=sorted(data["redirectUris"]), webOrigins=sorted(data["webOrigins"]))


def private(path, directory=False):
    st = path.lstat()
    require(path.is_absolute() and path.resolve() == path and st.st_uid == os.geteuid())
    if directory:
        require(stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700)
    else:
        require(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1)
    return path


def load(path):
    return json.loads(private(path).read_bytes(), object_pairs_hook=unique)


def save(path, record, directory):
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(json.dumps(record, sort_keys=True).encode())
            stream.flush()
            os.fsync(stream.fileno())
            os.link(tmp, path)
        finally:
            tmp.unlink()
    os.fsync(directory)


def apply(action, read, update, backup, *, scope=None, approval_id=None):
    import fcntl
    require(action in ("preflight", "register", "check", "rollback"))
    fd = os.open(private(backup.parent, True), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def current():
            portal = get_client(read, PORTAL)
            approval = get_client(read, APPROVAL, action in ("preflight", "rollback"))
            if action == "preflight":
                require(approval is None)
            if approval:
                if action == "register":
                    require(approval["enabled"] is False)
                if approval_id is not None:
                    require(approval["id"] == approval_id)
            return portal["id"], approval and approval["id"], subset(portal)

        pid, aid, observed = current()
        if action == "preflight" or (action == "register" and not os.path.lexists(backup)):
            extend(observed)
        if action == "preflight":
            require(not os.path.lexists(backup))
            return OLD + "/*" in observed["redirectUris"]
        if action == "register" and not os.path.lexists(backup):
            save(backup, dict(scope=scope, portal=pid, approval=aid, before=observed,
                              legacyWildcard=OLD + "/*" in observed["redirectUris"]), fd)
        saved = load(backup)
        require(saved["scope"] == scope and saved["portal"] == pid and
                (saved["approval"] == aid or (action == "rollback" and aid is None)))
        before = saved["before"]
        after = extend(before)
        target = before if action == "rollback" else after
        if normalized(observed) != normalized(target):
            payload = target
            allowed = [normalized(after if action == "rollback" else before)]
            if action == "rollback" and LOGOUT not in before["attributes"]:
                # Keycloak merges attributes. An empty value explicitly removes the key.
                payload = dict(before, attributes={**before["attributes"], LOGOUT: ""})
                # Recover only the exact partial restore left by the old omission-based request.
                allowed.append(normalized(dict(before, attributes=after["attributes"])))
            require(action != "check" and normalized(observed) in allowed)
            require(current() == (pid, aid, observed))
            update("clients/" + pid, payload)
        new_pid, new_aid, actual = current()
        require((pid, aid) == (new_pid, new_aid) and normalized(actual) == normalized(target))
        return saved["legacyWildcard"]
    finally:
        os.close(fd)

def cli():
    import fcntl
    action, = sys.argv[1:]
    require(os.environ["S0_LOGIN_PORT"] == "8443")
    host = os.environ["S0_LOGIN_HOST"]
    require(re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host))
    require(os.environ["S0_LOGIN_ID"] == os.environ["IDP_ID"])
    realm, origin, cid, rid, uid, root, folder = [os.environ[k] for k in
        ("REALM", "ORIGIN", "IDP_ID", "REALM_ID", "OWNER_ID", "PRIVATE", "S2_RECORD")]
    require(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", realm) and origin == ORIGIN
            and re.fullmatch("[0-9a-f]{64}", cid) and rid and re.fullmatch("[a-f0-9-]{36}", uid))
    path = private(Path(root), True)
    directory = private(Path(folder), True)
    require(path != directory and path not in directory.parents and directory not in path.parents)
    key = [realm, origin, uid, cid, rid]
    lock = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    def run(cmd, data=b""):
        return subprocess.run(cmd, input=data, capture_output=True, timeout=90, check=True).stdout
    require(run(["docker","inspect","--type","container","--format","{{.Id}} {{.State.Running}}",cid]
                ).decode().strip() == cid + " true")
    def kc(op, name, *args, body=None):
        cmd = ["docker","exec","-i",cid,"/opt/keycloak/bin/kcadm.sh",op,name,
               "--server","https://"+host+":8443","--realm","master"]
        if not name.startswith("realms/"):
            cmd += ["-r",realm]
        return run(cmd + list(args), b"" if body is None else json.dumps(body).encode())
    def read(name, *args):
        return json.loads(kc("get", name, *args), object_pairs_hook=unique)
    def update(name, body):
        kc("update", name, "-n", "-f", "-", body=body)
    policy = read("realms/" + realm,"--fields","id,realm")
    require(policy["id"] == rid and policy["realm"] == realm)
    approval_id = None
    if action != "preflight":
        require(load(path/"before")["key"] == key)
        approval_id = load(path/"client")
        require(isinstance(approval_id,str) and approval_id)
    if action in ("preflight","register"):
        import s0_portal
        evidence = s0_portal.collect()
        require(evidence == os.environ["S0_REVIEWED_SHA256"])
    wildcard = apply(action,read,update,directory/"portal-before.json",scope=key,approval_id=approval_id)
    print("OK", action, "LEGACY_PATH_WILDCARD", int(wildcard))


if __name__ == "__main__":
    try:
        sys.path.insert(0,str(Path(__file__).resolve().parent))
        cli()
    except Exception as exc:
        print("STOP S2", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
