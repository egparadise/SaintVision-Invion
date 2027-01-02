"""NB-265. Change only the single legacy portal redirect, before S2 registration."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def check(ok):
    if not ok:
        raise ValueError(sys._getframe(1).f_lineno)


def pin(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fingerprint(value):
    return pin(canonical(value))


def shape(s, obj):
    before = s.subset(obj)
    s.extend(before)
    check(not obj.get("rootUrl") or obj["rootUrl"] in (s.OLD, s.OLD + "/"))
    for key in ("baseUrl", "adminUrl", "frontchannelLogoutUrl"):
        check(not obj.get(key) or obj[key] in (s.OLD, s.OLD + "/"))
    attrs = obj["attributes"]
    for key in ("backchannel.logout.url", "frontchannel.logout.url"):
        check(not attrs.get(key))
    return before["redirectUris"] == [s.OLD + "/*"]


def transition(s, mode, read, update, scope, folder, fd, evidence, idle):
    path = folder / "redirect-before.json"

    def current():
        row = s.get_client(read, s.PORTAL)
        obj = read("clients/" + row["id"])
        check(obj["id"] == row["id"] and s.subset(obj) == s.subset(row))
        s.get_client(lambda *_: [obj], s.PORTAL)
        return obj

    obj = current()
    if mode == "s17":
        saved = s.load(folder / "portal-before.json")
        check(saved["scope"] == scope and obj["id"] == saved["portal"])
        check(saved["before"]["redirectUris"] == [s.OLD + "/callback"])
        check(s.normalized(s.subset(obj)) == s.normalized(s.extend(saved["before"])))
        check(current() == obj)
        print("S17_EXACT_OK LEGACY_PATH_WILDCARD 0")
        return

    check(mode in ("restore", "read-restore") or not os.path.lexists(folder / "portal-before.json"))
    check(s.get_client(read, s.APPROVAL, True) is None)
    wildcard = shape(s, obj)
    if mode == "read" and not wildcard:
        check(current() == obj)
        print("SKIP LEGACY_PATH_WILDCARD 0")
        return
    check(mode in ("read", "narrow", "restore", "read-restore"))
    summary = idle(obj["id"])
    record = dict(scope=scope, client=obj["id"], before=s.subset(obj), full=fingerprint(obj))
    if mode == "read":
        check(current() == obj)
        print("LEGACY_PATH_WILDCARD 1 WEB_ORIGIN_MATCH 1 LOGOUT_EXACT_COUNT",
              len(obj["attributes"][s.LOGOUT].split("##")) if s.LOGOUT in obj["attributes"] else 0)
        print("NB265_REVIEW", fingerprint(record), summary)
        return

    if os.path.lexists(path):
        stored = s.load(path)
        check(stored["scope"] == scope and stored["client"] == obj["id"])
        record = stored
    else:
        check(mode == "narrow" and wildcard)
    check(record["before"]["redirectUris"] == [s.OLD + "/*"])
    old = dict(obj, redirectUris=[s.OLD + "/*"])
    check(canonical(record["before"]) == canonical(s.subset(old)) and fingerprint(old) == record["full"])
    new = dict(old, redirectUris=[s.OLD + "/callback"])
    check(obj in (old, new))
    if mode == "read-restore":
        check(canonical(obj) == canonical(new))
        check(idle(obj["id"]) == summary and canonical(current()) == canonical(obj))
        print("NB265_RESTORE_REVIEW", fingerprint(record), summary)
        return
    evidence(fingerprint(record), summary, mode)
    if not os.path.lexists(path):
        s.save(path, record, fd)
    check(s.load(path) == record)
    target = new if mode == "narrow" else old
    check(s.get_client(read, s.APPROVAL, True) is None)
    check(idle(obj["id"]) == summary and canonical(current()) == canonical(obj))
    if obj != target:
        update("clients/" + obj["id"], {"redirectUris": target["redirectUris"]})
    check(canonical(current()) == canonical(target))
    print("OK", mode, "LEGACY_PATH_WILDCARD", int(mode == "restore"))


def main():
    import fcntl
    env = os.environ
    mode, = sys.argv[1:]
    check(os.geteuid() == 0 and env["S0_LOGIN_PORT"] == "8443")
    cid, host, realm, rid, uid = (env[k] for k in ("IDP_ID", "S0_LOGIN_HOST", "REALM", "REALM_ID", "OWNER_ID"))
    check(cid == env["S0_LOGIN_ID"] and re.fullmatch("[a-f0-9]{64}", cid))
    check(re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host))
    check(re.fullmatch("[A-Za-z0-9_-][A-Za-z0-9_.-]*", realm) and rid and re.fullmatch("[a-f0-9-]{36}", uid))
    kit = Path(env["S2_KIT"])
    check(kit.is_absolute() and kit.resolve(strict=True) == kit and kit.stat().st_uid == 0 and kit.stat().st_mode & 0o777 == 0o700)
    for n, digest in (("s2_loopback.py", "5057eb8b961c42b1ab15c01fd16e26cc2faeac8f0f119337acc245426822af35"),
                      ("s0_portal.py", "1b1408403f4e636e2afa110692db3d9b4007c53a66b24ca5160e479b86bb4dd3")):
        p = kit / n
        st = p.lstat()
        check(st.st_uid == 0 and st.st_nlink == 1 and st.st_mode == 0o100600)
        check(p.resolve(strict=True) == p and p.is_file() and pin(p.read_bytes()) == digest)
    sys.path.insert(0, str(kit))
    import s2_loopback as s
    import s0_portal
    folder = s.private(Path(env["S2_RECORD"]), True)
    check(env["ORIGIN"] == s.ORIGIN and s0_portal.collect() == env["S0_REVIEWED_SHA256"])
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def request(op, path, *args, body=None):
        cmd = ["docker", "exec", "-i", cid, "/opt/keycloak/bin/kcadm.sh", op, path,
               "--server", "https://" + host + ":8443", "--realm", "master"]
        if not path.startswith("realms/"):
            cmd += ["-r", realm]
        return subprocess.run(cmd + list(args), input=canonical(body) if body else b"",
                              capture_output=True, timeout=60, check=True).stdout

    def read(path, *args):
        return json.loads(request("get", path, *args), object_pairs_hook=s.unique)

    def verify():
        info = read("realms/" + realm, "--fields", "realm,id")
        check(info["id"] == rid and info["realm"] == realm)

    def update(path, body):
        request("update", path, "-n", "-f", "-", body=body)

    def idle(client):
        verify()
        counts = []
        for suffix in ("session-count", "offline-session-count"):
            count = read("clients/" + client + "/" + suffix)["count"]
            check(type(count) is int and count >= 0)
            counts.append(count)
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
        rows = read("events", "-q", "client=" + s.PORTAL, "-q", "dateFrom=" + cutoff.date().isoformat(),
                    "-q", "max=1")
        check(type(rows) is list and len(rows) <= 1)
        print("ACTIVE", counts[0], "OFFLINE", counts[1], "RECENT_EVENT_SEEN", int(bool(rows)))
        check(counts == [0, 0])
        return fingerprint(rows)

    def evidence(digest, summary, action):
        check(digest == env["NARROW_BEFORE"] and summary == env["NARROW_EVENTS"])
        check(re.fullmatch("[a-f0-9]{64}", env["NARROW_EVIDENCE"]) and len(set(env["NARROW_EVIDENCE"])) > 1)
        check(env["NARROW_DECISION"] == ("RESTORE_APPROVED" if action == "restore" else "NO_DEPENDENCY_30D"))
        check(env["NARROW_FROZEN"] == "YES" and env["NARROW_BACKUP"] == "VERIFIED")
        check(s0_portal.collect() == env["S0_REVIEWED_SHA256"])

    verify()
    transition(s, mode, read, update, [realm, s.ORIGIN, uid, cid, rid], folder, fd, evidence, idle)
    verify()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP NB265", type(exc).__name__, file=sys.stderr)
        sys.exit(2)
