"""node_founding_backup.store() alone: killed, raced, out of space, without a sync, and on storage that cannot do it."""
import errno
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys

from common import PY, note, run
import store_cut

BASE = Path("/root/store-trial")
ME = [PY, "-I", "-B", "-c", "import sys; sys.path.insert(0, sys.argv.pop(1)); import store_trial; store_trial.child(*sys.argv[1:])", str(Path(__file__).parent)]
DATA = b"s" * 64


def child(at, path, data="s"):
    """One store() in a program of its own."""
    b, path = store_cut.module(at.startswith("old")), Path(path)
    os.umask(0 if at == "open-umask" else 0o077)
    link, sync = os.link, os.fsync
    if at in ("write", "before", "after", "old-write"):
        store_cut.arm(at.removeprefix("old-"))
    if at == "late":  # both programs have written everything before either gives the name
        def late(*a, **k):
            print("ready", flush=True)
            sys.stdin.readline()
            return link(*a, **k)
        os.link = late
    if at in ("file-sync", "folder-sync"):
        def failing(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode) == (at == "folder-sync"):
                raise OSError(errno.EIO, "synthetic")
            return sync(fd)
        os.fsync = failing
    if at == "count":
        def counted(fd):
            print("folder synced" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file synced", flush=True)
            return sync(fd)
        os.fsync = counted
    b.store(path, data.encode() * 64)


def go(at, path, data="s"):
    return subprocess.run([*ME, at, str(path), data], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)


def whole(path, data=DATA):
    info = path.lstat()
    assert path.read_bytes() == data and (stat.S_IMODE(info.st_mode), info.st_uid, info.st_nlink) == (0o600, 0, 1) and stat.S_ISREG(info.st_mode), oct(info.st_mode)
    return info.st_ino


def refused(got, word):
    assert got.returncode == 1 and word in got.stderr, (got.returncode, got.stderr[-500:])


def main():
    BASE.mkdir(mode=0o700)
    path = BASE / "backup.sig"
    for at in ("write", "before"):
        got = go(at, path)
        assert got.returncode == -signal.SIGKILL and not list(BASE.iterdir()), (at, got.returncode, got.stderr[-500:])
        note("CUT store", at, ": no file and no leftover name")
    got = go("after", path)
    assert got.returncode == -signal.SIGKILL
    first = whole(path)
    got = go("count", path)
    assert got.returncode == 0 and got.stdout.split("\n")[:-1] == ["folder synced"] and whole(path) == first, got
    note("CUT store after : whole, and the same bytes again only sync the folder")
    refused(go("plain", path, "x"), "refuse replacement")
    assert whole(path) == first
    for torn in (b"", DATA[:32]):
        path.write_bytes(torn)
        refused(go("plain", path), "refuse replacement")
        assert path.read_bytes() == torn
    path.unlink()
    path.symlink_to("elsewhere")
    refused(go("plain", path), "root-owned protected path")
    path.unlink()
    note("REFUSED store over other bytes, a cut file and a link; each stays as it was")

    got = go("old-write", path)
    assert got.returncode == -signal.SIGKILL and path.read_bytes() == DATA[:32]
    for at in ("old", "plain"):
        refused(go(at, path), "refuse replacement")
    path.unlink()
    note("FACT before the fix the same stop leaves half a file, and every later try is refused")

    for other in ("s", "x"):
        two = [subprocess.Popen([*ME, "late", str(path), data], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for data in ("s", other)]
        assert [p.stdout.readline() for p in two] == ["ready\n"] * 2 and not path.exists()
        ends = [(p.communicate("\n", timeout=60), p.returncode) for p in two]
        assert ends[0][1] == 0 and ends[1][1] == (other != "s"), ends
        assert other == "s" or "refuse replacement" in ends[1][0][1]
        whole(path)
        assert [p.name for p in BASE.iterdir()] == ["backup.sig"]
        path.unlink()
    note("OK two at once: the same bytes both finish, other bytes are refused")

    got = go("file-sync", path)
    refused(got, "synthetic")
    assert not list(BASE.iterdir())
    refused(go("folder-sync", path), "synthetic")
    first = whole(path)
    refused(go("folder-sync", path), "synthetic")
    assert go("plain", path).returncode == 0 and whole(path) == first
    path.unlink()
    assert go("open-umask", path).returncode == 0
    whole(path)
    note("OK a failed sync is never a success; the next try finishes. 0600, root, one link under any umask")

    small, fat = BASE / "small", BASE / "fat"
    for folder in (small, fat):
        folder.mkdir(mode=0o700)
    run("mount", "-t", "tmpfs", "-o", "size=8k,mode=700", "tmpfs", str(small))
    run("truncate", "-s", "8M", str(BASE / "fat.img"))
    run("mkfs.vfat", str(BASE / "fat.img"))
    run("mount", "-o", "loop,umask=077", str(BASE / "fat.img"), str(fat))
    (small / "full").write_bytes(b"x" * 4096)
    try:
        (small / "more").write_bytes(b"x" * 8192)
    except OSError:
        pass
    before = sorted(p.name for p in small.iterdir())
    refused(go("plain", small / "backup.sig"), "No space left")
    assert sorted(p.name for p in small.iterdir()) == before
    refused(go("plain", fat / "backup.sig"), "NotImplementedError: backup storage lacks unnamed files")
    assert not list(fat.iterdir())
    for folder in (small, fat):
        run("umount", str(folder))
    note("REFUSED store on a full disk and on storage without unnamed files; nothing is left")
