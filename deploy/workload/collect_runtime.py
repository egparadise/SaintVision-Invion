"""Copy only Python, its standard library and the shared libraries they load.

Runs inside the pinned base while deploy/workload/Dockerfile is built. No shell,
package manager, pip, Git or test program is copied. No network is used.
"""
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

OMIT = {"site-packages", "ensurepip", "idlelib", "tkinter", "turtledemo", "turtle.py", "test", "tests",
        "lib2to3", "__pycache__"}
LIBRARY = re.compile(r"\.so(\.[0-9]+)*$|/ld-linux-x86-64\.so\.2$")


def omitted(folder, names):
    return [n for n in names if n in OMIT or n.startswith(("config-3.", "_tkinter."))]


def libraries(files):
    """The resolved paths ldd reports; a missing library stops the build."""
    found = set()
    for path in files:
        done = subprocess.run(["ldd", str(path)], capture_output=True, text=True)
        if done.returncode and "not a dynamic executable" not in done.stderr:
            raise SystemExit(f"ldd failed for {path.name}")
        if "not found" in done.stdout:
            raise SystemExit(f"{path.name} needs a library the base does not have")
        found.update(Path(word) for line in done.stdout.splitlines() for word in line.split()
                     if word.startswith("/"))
    return found


def owner(path):
    """The Debian package and version of one library. dpkg records either side of /usr."""
    for name in (str(path), str(path).removeprefix("/usr"), "/usr" + str(path)):
        done = subprocess.run(["dpkg", "-S", name], capture_output=True, text=True)
        if not done.returncode:
            package = done.stdout.split(": ")[0].split(",")[0]
            version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", package], text=True)
            return package.split(":")[0], version
    raise SystemExit(f"No package owns {path}")


def main(root):
    root.mkdir()
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    source, target = Path("/usr/local"), root / "usr/local"
    (target / "bin").mkdir(parents=True)
    shutil.copy2(source / "bin" / ("python" + version), target / "bin" / ("python" + version))
    shutil.copytree(source / "lib" / ("python" + version), target / "lib" / ("python" + version),
                    ignore=omitted, symlinks=True)
    (target / "lib" / ("python" + version) / "site-packages").mkdir()
    # The supervisor gives work PATH=/usr/bin:/bin; the approved path is /usr/local/bin/python3.
    (root / "usr/bin").mkdir()
    for name in ("python3", "python"):
        (target / "bin" / name).symlink_to("python" + version)
        (root / "usr/bin" / name).symlink_to("/usr/local/bin/python" + version)

    loaded = [target / "bin" / ("python" + version), *target.rglob("*.so*")]
    needed = libraries(p for p in loaded if p.is_file())
    # Python loads this one by name when a thread is cancelled.
    needed.add(Path("/usr/lib/x86_64-linux-gnu/libgcc_s.so.1"))
    needed |= libraries(needed)
    packages = {}
    for name in ("lib", "lib64"):
        (root / "usr" / name).mkdir(exist_ok=True)
        (root / name).symlink_to("usr/" + name)
    for path in sorted(needed):
        real = path.resolve()
        if real.is_relative_to("/usr/local"):
            place = root / str(path).lstrip("/")
        else:
            package, number = owner(real)
            packages[package] = number
            wanted = str(path)
            place = root / (wanted if wanted.startswith("/usr/") else "/usr" + wanted).lstrip("/")
        place.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(real, place)
        place.chmod(0o755)
    # Small terminal descriptions so Python's line editor works in the web terminal.
    shutil.copytree("/usr/share/terminfo", root / "usr/share/terminfo", symlinks=True)
    # Time zones, for example zoneinfo.ZoneInfo("Asia/Seoul").
    shutil.copytree("/usr/share/zoneinfo", root / "usr/share/zoneinfo", symlinks=True)
    for package in ("ncurses-base", "tzdata"):
        packages[package] = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", package], text=True)

    etc = root / "etc"
    etc.mkdir()
    (etc / "passwd").write_text("workload:x:65532:65532::/workspace:/nonexistent\n", "ascii")
    (etc / "group").write_text("workload:x:65532:\n", "ascii")
    (etc / "ld.so.conf").write_text("/usr/local/lib\n/usr/lib/x86_64-linux-gnu\n", "ascii")
    subprocess.run(["ldconfig", "-r", str(root)], check=True)
    shutil.rmtree(root / "var", ignore_errors=True)

    # Bytecode is checked by neither time nor content: the root is read-only and
    # packaging sets every time to zero, which would discard ordinary bytecode.
    subprocess.run([sys.executable, "-I", "-m", "compileall", "-q", "-j", "1", "--invalidation-mode",
                    "unchecked-hash", "-s", str(root), "-p", "/", str(target / "lib" / ("python" + version))],
                   check=True, env={"PYTHONHASHSEED": "0", "LD_LIBRARY_PATH": "/usr/local/lib"})
    program = target / "bin" / ("python" + version)
    loadable = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        mapped = path.is_file() and (path == program or LIBRARY.search(path.as_posix()))
        path.chmod(0o755 if mapped or path.is_dir() else 0o644)
        if mapped:
            loadable[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    share = root / "usr/share/saintvision"
    share.mkdir(parents=True)
    (share / "contents.json").write_text(json.dumps(dict(
        python=platform.python_version(),
        debian=Path("/etc/debian_version").read_text("ascii").strip(),
        libraries=packages,
        loadable=loadable,
        modules=sorted(m for m in sys.stdlib_module_names if m not in OMIT | {"turtle", "antigravity", "this"}
                       and not m.startswith("_") and find_spec(m)),
    ), sort_keys=True, separators=(",", ":")) + "\n", "ascii")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
