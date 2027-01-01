"""Compare signed relocation evidence with the recovery checkpoint and restored journal."""
import hashlib
import json
import os
import re
import stat
from contextlib import ExitStack

from node_fixed_files import PublicationPending, stable_read
from node_fixed_backup import signed_document
from node_transition_approval import HEX, TRUST, digest, require

PURPOSE = "saintvision/node-fixed-journal-relocation/v4"


class PolicyRenameDuringScan(ValueError):
    pass


def snapshot(directory, owner=1000, *, startup=False, publication=None, storage=None):
    """Hash the journal contents and measure the actual state mount without following links."""
    require(directory.is_absolute() and ".." not in directory.parts, "unsafe state source")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    from node_fixed_files import MARKER
    from node_fixed_host import check_objects, founding_objects
    objects = None
    if any(os.path.lexists(d/MARKER) for d in (directory.parent,directory,directory/"journal")):
        require(owner==1000 and directory.name=="state","unexpected marked state")
        objects = founding_objects(directory.parent)
        check_objects(objects)

    def meta(item):
        return (item.st_dev, item.st_ino, item.st_mode, item.st_uid, item.st_gid,
                item.st_nlink, item.st_size, item.st_mtime_ns, item.st_ctime_ns)

    def tree(fd, *, root=False):
        start = meta(os.fstat(fd))
        records = []
        all_records = []
        with os.scandir(fd) as entries:
            inodes = {entry.name: entry.inode() for entry in entries}
        names = sorted(inodes)
        if root and publication is not None:
            # Open the staging inode before inspecting the name it may replace.
            names.sort(key=lambda name: not name.startswith(".peer-policy-"))
        for name in names:
            def same(value, message):
                if not value and publication is not None and root and name == ".peer-policy":
                    raise PolicyRenameDuringScan(message)
                require(value, message)

            if root and name.startswith(".peer-policy-") and publication is None:
                raise ValueError("unfinished policy file in stopped journal")
            if root and publication is not None and name.startswith(".peer-policy-"):
                suffix = name.removeprefix(".peer-policy-")
                require(re.fullmatch(r"0|[1-9][0-9]{0,9}", suffix) and int(suffix) <= 0xffffffff
                        and publication.get("seen") is None, "unexpected policy staging file")
                try:
                    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except FileNotFoundError:
                    # getdents supplied the inode before rename. A fresh scan must
                    # verify that exact inode, expected bytes, mode and owner at the final name.
                    publication["seen"] = (name, start[0], inodes[name])
                    raise PolicyRenameDuringScan("unverified policy staging file") from None
                with os.fdopen(child, "rb") as stream:
                    item = os.fstat(child)
                    require(stat.S_ISREG(item.st_mode) and item.st_nlink == 1 and item.st_uid == owner
                            and stat.S_IMODE(item.st_mode) == 0o600 and item.st_ino == inodes[name],
                            "unsafe policy staging file")
                    payload = stream.read(len(publication["expected"]) + 1)
                    require(payload in (b"", publication["expected"]), "invalid staged policy bytes")
                    publication["seen"] = (name, item.st_dev, item.st_ino)
                continue
            item = os.stat(name, dir_fd=fd, follow_symlinks=False)
            mode = stat.S_IMODE(item.st_mode)
            if root and name==MARKER and objects:
                require(item.st_uid==item.st_gid==0 and stat.S_ISREG(item.st_mode)
                        and item.st_ino==objects[2]["markerInode"] and mode==0o400, "changed journal marker")
            else:
                require(item.st_uid == owner and mode & 0o077 == 0, "unexpected journal owner or mode")
            if stat.S_ISDIR(item.st_mode):
                child = os.open(name, flags, dir_fd=fd)
                try:
                    require(meta(os.fstat(child)) == meta(item), "journal directory replaced")
                    value = tree(child)
                finally:
                    os.close(child)
                kind = "directory"
            else:
                require(stat.S_ISREG(item.st_mode) and item.st_nlink == 1, "unexpected journal entry")
                child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(child, "rb") as stream:
                    same(meta(os.fstat(child)) == meta(item), "journal file replaced")
                    value = hashlib.file_digest(stream, "sha256").hexdigest()
                    same(meta(os.fstat(child)) == meta(item), "journal file changed")
                kind = "file"
            same(meta(os.stat(name, dir_fd=fd, follow_symlinks=False)) == meta(item),
                    "journal entry changed")
            if root and name==MARKER and objects:
                require(value==objects[2]["markerSha256"], "journal marker bytes differ")
            record = [name, kind, mode, item.st_uid, item.st_gid, value]
            if root and publication is not None:
                all_records.append(record)
            if startup and root and storage and name == storage[0]:
                require(kind == "file" and mode == 0o600 and item.st_gid == owner and value == storage[1],
                        "initial storage floor differs")
                if publication is not None:
                    publication["storage"] = True
            elif startup and root and name in (".lock", ".peer-policy"):
                require(kind == "file", "invalid startup metadata")
                if publication is not None and name == ".peer-policy":
                    publication["floor"] = (item.st_dev, item.st_ino, value, mode)
            else:
                records.append(record)
        if root and publication is not None and meta(os.fstat(fd)) != start:
            raise PolicyRenameDuringScan("journal directory changed")
        require(meta(os.fstat(fd)) == start, "journal directory changed")
        if root and publication is not None:
            publication["complete"] = digest(json.dumps(all_records, separators=(",", ":"), ensure_ascii=True).encode())
        return digest(json.dumps(records, separators=(",", ":"), ensure_ascii=True).encode())

    with ExitStack() as opened:
        fd = os.open("/", flags)
        opened.callback(os.close, fd)
        for component in directory.parts[1:]:
            fd = os.open(component, flags, dir_fd=fd)
            opened.callback(os.close, fd)
        state = os.fstat(fd)
        root = os.open("journal", flags, dir_fd=fd)
        opened.callback(os.close, root)
        journal = os.fstat(root)
        require(journal.st_uid == owner and stat.S_IMODE(journal.st_mode) == 0o700, "unsafe journal directory")
        for name in ("identity.json", ".peer-policy"):
            require(stat.S_ISREG(os.stat(name, dir_fd=root, follow_symlinks=False).st_mode),
                    "restored journal lacks identity or policy floor")
        content = tree(root, root=True)
        if publication is not None and meta(os.stat("journal", dir_fd=fd, follow_symlinks=False)) != meta(journal):
            raise PolicyRenameDuringScan("journal directory changed")
        require(meta(os.stat("journal", dir_fd=fd, follow_symlinks=False)) == meta(journal)
                and meta(os.stat(directory, follow_symlinks=False)) == meta(state), "state path changed")
        if objects:
            require(objects==founding_objects(directory.parent),"changed founding objects")
            return {"source":str(directory),"objects":objects,"journal":content}
        return {"source": str(directory), "device": state.st_dev, "inode": state.st_ino, "journal": content}


def preserved_after_start(directory, expected, floor_bytes, *, original=None, owner=1000, storage=None):
    """Permit one atomic floor rename. Every complete scan must match the signed job journal."""
    pending = None
    def sample():
        nonlocal pending
        publication = {"expected": floor_bytes}
        try:
            measured = snapshot(directory, owner, startup=True, publication=publication, storage=storage)
        except PolicyRenameDuringScan:
            seen = publication.get("seen") or pending
            if seen is None:
                raise
            floor = (directory / "journal" / ".peer-policy").lstat()
            require((floor.st_dev, floor.st_ino) == seen[1:], "unverified policy rename")
            measured = None
        seen = publication.get("seen")
        if seen:
            require(pending in (None, seen), "more than one policy staging inode")
            pending = seen
        if measured is not None:
            require(measured == expected, "predecessor identity or job files differ")
        if original is not None and measured is not None and publication["floor"][2] != digest(floor_bytes):
            require(dict(measured, journal=publication["complete"]) == original, "prior journal differs")
            raise PublicationPending("verified predecessor still serving during startup")
        if seen or measured is None:
            raise PublicationPending("unfinished policy publication; retain journal for inspection")
        if storage and not publication.get("storage"):
            raise PublicationPending("initial storage floor not committed")
        floor = publication["floor"]
        require(floor[2:] == (digest(floor_bytes), 0o600), "published floor differs")
        if pending:
            require(floor == (*pending[1:], digest(floor_bytes), 0o600), "policy staging file did not become floor")
        return floor, measured

    return stable_read(sample)


def verify_relocation(*, raw, signature, node, tenant, epoch, previous, generation,
                      checkpoint, directory, trust=TRUST):
    """previous, checkpoint and generation come from the last verified durable record."""
    approval = signed_document(raw, signature, PURPOSE, trust)
    expected = {"purpose", "expires", "node", "tenant", "epoch", "previous", "generation", "from", "to"}
    require(set(approval) == expected and (approval["node"], approval["tenant"], approval["epoch"]) ==
            (node, tenant, epoch), "relocation identity differs")
    require(HEX.fullmatch(previous) and approval["previous"] == previous
            and type(approval["generation"]) is int and approval["generation"] == generation + 1,
            "relocation predecessor or generation differs")
    measured = snapshot(directory)
    require("objects" not in checkpoint and "objects" not in measured,
            "founding marker relocation is unsupported")
    require(approval["from"] == checkpoint and approval["to"] == measured
            and measured["journal"] == checkpoint["journal"], "restored journal or source differs")
    require((measured["device"], measured["inode"]) != (checkpoint["device"], checkpoint["inode"]),
            "unchanged state inode")
    return measured
