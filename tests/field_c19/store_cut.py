"""The product's founding backup command on PC4, killed at one place of its own store().

store_cut.py store:[old:]FILE:AT <the command's arguments>. FILE is backup.json, backup.sig or pin. AT is write (half is written), before or after
the name. `old` puts back the function as it was before the fix, to show what it leaves."""
import os
from pathlib import Path
import signal
import sys

REPO = Path("/opt/saintvision/repo")
OLD = '''
def store(path, data):
    from node_issuance_authority import append
    if path.exists():
        require(secure(path).read_bytes() == data, "refuse replacement")
    else:
        append(path, data)
'''


def arm(at, reached=None):
    """From here on this process dies at the place."""
    link, fdopen = os.link, os.fdopen

    def die():
        if reached:
            Path(reached).touch()
        os.kill(os.getpid(), signal.SIGKILL)

    class Half:
        def __init__(self, fd, mode):
            self.stream = fdopen(fd, mode)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.stream.close()

        def write(self, data):
            os.write(self.stream.fileno(), data[:len(data) // 2])
            os.fsync(self.stream.fileno())
            die()

    if at == "write":
        os.fdopen = Half
    elif at == "before":
        os.link = lambda *a, **k: die()
    elif at == "after":
        os.link = lambda *a, **k: (link(*a, **k), die())
    else:
        raise ValueError(at)


def module(old=False):
    sys.path.insert(0, str(REPO / "tools"))
    import node_founding_backup as b
    if old:
        exec(OLD, vars(b))
    return b


if __name__ == "__main__":
    place, args = sys.argv[1].split(":"), sys.argv[2:]
    b = module("old" in place)
    kind, at, plain = place[-2], place[-1], b.store

    def store(path, data):
        if kind == ("pin" if path.suffix == ".sha256" else path.name):
            arm(at, "/root/cut-backup/reached")
        plain(path, data)
    b.store = store
    try:
        b.endpoint(args)
    except Exception as exc:
        sys.exit("Backup stopped: " + type(exc).__name__)
