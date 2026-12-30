"""Print only repository source locations and allowlisted exception classes from private CI stderr."""
import re
import sys
from first_record_wal_diagnostics import WAL_LINE
from pathlib import Path


DB_SAMPLE = re.compile(r"db-sample (python|postgres|subprocess|import) pilot=[0-9]{1,6}")
DB_STOP = re.compile(r"node2 stage-leaf-rotation-batch db-(before|after) marker=[01]")


CHILD_ERRORS = frozenset(("ValueError", "AssertionError", "RuntimeError", "KeyError", "OSError",
                          "TimeoutError", "TimeoutExpired", "CalledProcessError", "FixtureGuardRefusal",
                          "InvalidSignature", "OperationalError", "InsufficientPrivilege", "CheckViolation",
                          "UndefinedTable", "UndefinedColumn", "UniqueViolation", "ForeignKeyViolation",
                          "SerializationFailure", "LockNotAvailable", "HarnessError", "UnknownFailure"))


def child_location(command, path, root):
    """Return bounded, public fields from the last child traceback."""
    if command not in ("three-transition", "three-renew", "four-renew", "five-renew", "add-pc1", "add-pc5"):
        return
    files = {p.resolve(): p.relative_to(root).as_posix()
             for part in ("tests", "tools") for p in (root / part).glob("*.py")}
    frames = []
    kind = "UnknownFailure"
    nested = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if DB_STOP.fullmatch(line.rstrip()) or DB_SAMPLE.fullmatch(line.rstrip()):
            print(line.rstrip(), file=sys.stderr)
        if re.fullmatch(r"worker-observer (docker|arguments|floor|response|unknown)", line):
            print(line, file=sys.stderr)
        issuer = re.fullmatch(r"IssuerCoordinate (control|custodian) ([a-z_0-9]+[.]py) ([0-9]{1,6})", line)
        if issuer and (root / "tools" / issuer[2]).is_file():
            nested.append((issuer[2], issuer[3]))
        worker = re.fullmatch(r"worker-frame ([a-z_][a-z_0-9]*[.]py):([0-9]{1,6})", line)
        if worker and (root / "tools" / worker[1]).is_file():
            nested.append((worker[1], worker[2]))
        worker_error = re.fullmatch(r"worker-error ([A-Za-z]+)", line)
        if worker_error and worker_error[1] in CHILD_ERRORS:
            print(f"child-stage {command} {worker_error[1]}", file=sys.stderr)
        if line.startswith("Traceback (most recent call last):"):
            frames = []
            kind = "UnknownFailure"
        frame = re.match(r'^ *File "([^"]+)", line ([0-9]{1,6}), in ', line)
        if frame and (file := files.get(Path(frame[1]).resolve())):
            frames.append((file, frame[2]))
        exc = re.match(r"^(?:[A-Za-z_][A-Za-z_0-9]*\.)*([A-Za-z_][A-Za-z_0-9]*)(?::|$)", line)
        if exc and exc[1] in CHILD_ERRORS:
            kind = exc[1]
    print(f"child-stage {command} {kind}", file=sys.stderr)
    for file, line in (frames[-8:] + nested[-8:]):
        print(f'  File "{file}", line {line}, in stage', file=sys.stderr)


def locations(stream, root):
    sources = {p.name for parent in ("tools", "tests") for p in (root / parent).glob("*.py")}
    frame = re.compile(r'^ *File "([^"]+)", line ([0-9]{1,6}), in ')
    error = re.compile(r"^(?:[A-Za-z_]+[.])*(ValueError|AssertionError|KeyError|"
                       r"FileNotFoundError|ImportError|RuntimeError|CalledProcessError|"
                       r"TimeoutExpired|PermissionError|AttributeError|TypeError|SyntaxError):")
    for line in stream:
        child = re.fullmatch(r"child-stage (three-transition|three-renew|four-renew|five-renew|add-pc1|add-pc5) ([A-Za-z]+)", line.rstrip())
        if DB_STOP.fullmatch(line.rstrip()) or DB_SAMPLE.fullmatch(line.rstrip()):
            print(line.rstrip())
        if re.fullmatch(r"worker-observer (docker|arguments|floor|response|unknown)", line.rstrip()):
            print(line.rstrip())
        if child and child[2] in CHILD_ERRORS:
            print(child[0])
        if WAL_LINE.fullmatch(line.rstrip()) or re.fullmatch(r"first-record attempt=[123] outcome=(?:RECORDED|REFUSED_(?:baseline|seal|insert)_[A-Z_]{1,50}) seconds=[0-9]+\.[0-9]{2}", line.rstrip()):
            print(line.rstrip())
        match = frame.match(line)
        if match and Path(match[1]).name in sources:
            print(f"{Path(match[1]).name}:{match[2]}")
        match = error.match(line)
        if match:
            print(match[1])


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", errors="replace") as private:
        locations(private, Path(__file__).resolve().parents[1])
