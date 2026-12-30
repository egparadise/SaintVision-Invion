"""Record the pre-implementation command refusals from the original packaged entry point."""
import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile

BASE = "42923bac555b67536d33415d47facff07efde481"
ACTIONS = ("install", "resume-publication", "verify-settled", "finalize", "attest-finalized")
MARKER = "OLD_FIXED_COMMAND_UNIMPLEMENTED"


def child(cli, argv):
    def trace(frame, event, value):
        if (event == "exception" and frame.f_code.co_name == "dispatch"
                and Path(frame.f_code.co_filename) == cli.with_name("node_fixed_host.py")
                and str(value[1]) == "unsupported signed fixed layout operation"):
            print(MARKER, file=sys.stderr)
        return trace
    sys.argv = [str(cli), *argv]
    sys.path.insert(0, str(cli.parent))
    sys.settrace(trace)
    runpy.run_path(str(cli), run_name="__main__")


def unpack(archive, target):
    for entry in archive:
        path = target / entry.name
        if not path.resolve().is_relative_to(target.resolve()):
            raise ValueError("unexpected archive path")
        if entry.isdir():
            continue
        if not entry.isfile():
            raise ValueError("unexpected archive member")
        path.parent.mkdir(parents=True, exist_ok=True)
        with archive.extractfile(entry) as source, path.open("xb") as dest:
            dest.write(source.read())


def prove(repository, root, bundle, receipt):
    with tempfile.TemporaryDirectory(prefix="old-fixed-floor-") as tmp:
        temp = Path(tmp)
        source = subprocess.check_output(["git","-C",str(repository),"archive",BASE,"tools"])
        with tarfile.open(fileobj=io.BytesIO(source)) as old:
            unpack(old, temp)
        package = temp / "operator.tar"
        subprocess.run([sys.executable, "-B", str(temp / "tools/package_normal_renewal.py"),
                        "--repository", os.getenv("TRANSITION_OPERATING_CHECKOUT", str(repository)),
                        "--output", str(package)], check=True)
        with tarfile.open(package) as files:
            unpack(files, temp / "package")
        cli = temp / "package/deploy/lan/worker_leaf_rotation.py"
        for action in ACTIONS:
            args = [action,"--worker-root",str(root)]
            if action != "verify-settled":
                args.extend(["--bundle",str(bundle)])
            if action == "finalize":
                args.extend(["--commit-receipt",str(receipt)])
            result = subprocess.run([sys.executable,"-B",__file__,"_child",str(cli),*args],
                                    capture_output=True, timeout=30)
            if result.returncode != 1 or result.stdout or MARKER.encode() not in result.stderr.splitlines():
                raise AssertionError(f"{action} did not reach the missing baseline dispatch")
            print(f"{BASE[:8]} {action} refused in packaged fixed dispatch (exit 1)")


if __name__ == "__main__":
    if sys.argv[1:2] == ["_child"]:
        child(Path(sys.argv[2]), sys.argv[3:])
    else:
        prove(*(Path(a).resolve() for a in sys.argv[1:]))
