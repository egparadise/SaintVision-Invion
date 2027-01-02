"""The configuration mounts of the three servers, compared one by one. Docker lists mounts in no fixed order."""
ROOT = "/run/saintvision"
WANTED = {"saintvision-control-plane": (ROOT,), "saintvision-worker": (ROOT, ROOT+"-worker"), "saintvision-observer": (ROOT+"-observer",)}


def settings(name, spec):
    """Path -> mount. Exactly the paths of docker-compose.prod.yml, each one a read-only volume."""
    rows = [m for m in spec["Mounts"] if m["Destination"].startswith(ROOT)]
    found = {m["Destination"]: m for m in rows}
    assert len(rows) == len(found) and set(found) == set(WANTED[name]), (name, "unexpected configuration mounts", sorted(found))
    assert all(m["Type"] == "volume" and m["Name"] and m["RW"] is False for m in rows), (name, "not a read-only volume")
    return found


def volumes(name, spec):
    return {path: m["Name"] for path, m in settings(name, spec).items()}


def same(name, before, spec):
    """Every path must still have its own volume. Says which one differs, never the name of a volume."""
    after = volumes(name, spec)
    assert set(before) == set(after), (name, "different paths")
    wrong = [path for path in sorted(after) if after[path] != before[path]]
    for path in sorted(after):
        known = [other for other in sorted(before) if before[other] == after[path]]
        print("SETTINGS_MOUNT", name, path, "same" if path not in wrong else "DIFFERENT, now " + ("that of "+known[0] if known else "another volume"), flush=True)
    assert not wrong, (name, "volume changed", wrong)


def configured(api, worker):
    """What docker-compose.prod.yml makes of the two names that are put into the environment file."""
    return {"saintvision-control-plane": {ROOT: api}, "saintvision-worker": {ROOT: api, ROOT+"-worker": worker},
            "saintvision-observer": {ROOT+"-observer": worker+"-observer"}}
