"""Build from a single tracked revision, without copying local Git config or worktree files."""
import os
from pathlib import Path
import subprocess as sp
import tempfile


def git(*args):
    return sp.check_output(["git", *args]).strip()


def main():
    rev = git("rev-parse", "HEAD").decode("ascii")
    if rev != os.environ["APPROVED_SHA"] or git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("Clean approved revision required")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "Dockerfile").write_bytes(git("show", rev + ":deploy/Dockerfile.pc4-restore") + b"\n")
        (root / "requirements-core.txt").write_bytes(git("show", rev + ":requirements-core.txt") + b"\n")
        # Include only the checked tree, its blobs and the single shallow commit.
        names = [rev.encode(), git("rev-parse", rev + "^{tree}")]
        names.extend(git("ls-tree", "-r", "-t", "--format=%(objectname)", rev).splitlines())
        with (root / "tree.pack").open("xb") as out:
            sp.run(["git", "pack-objects", "--stdout", "--quiet"], input=b"\n".join(names)+b"\n",
                   stdout=out, check=True)
        sp.run(["docker", "build", "--pull=false", "--build-arg", "SOURCE="+rev,
                "--tag", "pc4-check", tmp], check=True)


if __name__ == "__main__":
    main()
