"""Print only repository source locations and allowlisted exception classes from private CI stderr."""
import re
import sys
from first_record_wal_diagnostics import WAL_LINE
from fleet_child import public_child
from pathlib import Path


DB_SAMPLE = re.compile(r"db-sample (python|postgres|subprocess|import) pilot=[0-9]{1,6}")
DB_STOP = re.compile(r"node2 stage-leaf-rotation-batch db-(before|after) marker=[01]")


CHILD_ERRORS = frozenset(("ValueError", "AssertionError", "RuntimeError", "KeyError", "OSError",
                          "TimeoutError", "TimeoutExpired", "CalledProcessError", "FixtureGuardRefusal",
                          "InvalidSignature", "OperationalError", "InsufficientPrivilege", "CheckViolation",
                          "UndefinedTable", "UndefinedColumn", "UniqueViolation", "ForeignKeyViolation",
                          "SerializationFailure", "LockNotAvailable", "HarnessError", "UnknownFailure"))


CHILD_ERRORS |= frozenset(("DomainError", "RaiseException", "UndefinedFunction",
                            "DeadlockDetected", "InvalidAuthorizationSpecification",
                            "InvalidSchemaName", "PermissionError", "FileNotFoundError",
                            "TypeError", "AttributeError", "StopIteration"))
REFUSALS = frozenset(("LEASE-0003", "RES-0004", "NODE-0062", "42501", "23514",
                      "42P01", "42703", "42883", "40P01", "55P03", "P0001",
                      "not-running", "docker", "arguments", "floor", "response", "unknown"))
PHASES = frozenset(("hold", "begin_restart", "require_idle_node", "_advance",
                    "_scope", "publish", "observe-floor", "replacement-boot"))


PRESERVATION = {
    "missing or changed columns: ": "schema-changed",
    "unapproved columns: ": "schema-extra",
    "preserved observation state differs": "observation-state",
    "preserved registration acquired an association": "associated",
    "signed registration row differs": "digest-differs",
}


CLEAR_REASONS = {
    "two survivors: assignment requires an owner policy decision": "owner-policy",
    "survivor renewal and verified restore required": "restore-required",
    "unrecognized active channel": "unexpected-channel",
    "replacement requires fresh readiness and new restore evidence": "replacement-readiness",
    "replacement roster differs": "replacement-roster",
    "previously verified survivor membership changed": "membership-changed",
    "survivor closure, fresh channel or heartbeat changed": "survivor-readiness",
    "withdrawal release evidence is immutable": "restore-consumption",
    "unsettled overlap or stale clear snapshot": "overlap-unsettled",
}
PHASES |= {"clear"}
REFUSALS |= set(CLEAR_REASONS.values()) | {
    "AUTH-0060", "AUTH-0062", "AUTH-0063", "GRAPH-0003", "IDEM-0001", "VAL-0003",
    "P0002", "P0003",
}


def public_refusal(line):
    parts = line.split(" ")
    return (len(parts) == 4 and parts[0] == "renewal-refused" and parts[1] in PHASES
            and parts[2] in CHILD_ERRORS and parts[3] in REFUSALS)


def report_refusal(exc, stage):
    import traceback
    for frame in traceback.extract_tb(exc.__traceback__):
        if Path(frame.filename).name in ("node_renewal.py", "containment.py") and frame.name in PHASES:
            stage = frame.name
    kind = type(exc).__name__
    code = getattr(exc, "sqlstate", None) or getattr(exc, "code", None)
    if stage == "clear":
        primary = getattr(getattr(exc, "diag", None), "message_primary", None)
        code = CLEAR_REASONS.get(primary, code)
    if stage in PHASES:
        print("renewal-refused", stage, kind if kind in CHILD_ERRORS else "UnknownFailure",
              code if isinstance(code, str) and code in REFUSALS else "unknown", file=sys.stderr)


PACKAGED = {"fixed_worker_plain_rotation.py", "fixed_worker_leaf_rotation.py",
            "worker_leaf_rotation.py", "peer_policy_phase.py"}


def child_location(command, path, root):
    """Return bounded, public fields from the last child traceback."""
    if command not in ("three-transition", "three-renew", "four-renew", "five-renew", "five-rerenew", "add-pc1", "add-pc5"):
        return
    files = {p.resolve(): p.relative_to(root).as_posix()
             for part in ("tests", "tools") for p in (root / part).glob("*.py")}
    frames = []
    kind = "UnknownFailure"
    nested = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        for prefix, reason in PRESERVATION.items():
            if line.startswith("ValueError: " + prefix):
                print("preservation-refused", reason, file=sys.stderr)
        if public_child(line):
            print(line, file=sys.stderr)
        if public_refusal(line):
            kind = line.split(" ")[2]
            print(line, file=sys.stderr)
        if DB_STOP.fullmatch(line.rstrip()) or DB_SAMPLE.fullmatch(line.rstrip()):
            print(line.rstrip(), file=sys.stderr)
        if re.fullmatch(r"worker-observer (docker|arguments|floor|floor-(?:identity|ctime|length|links|mode|type|owner|open|missing|prior|target|repeat|version)|response|unknown)", line):
            print(line, file=sys.stderr)
        issuer = re.fullmatch(r"IssuerCoordinate (control|custodian) ([a-z_0-9]+[.]py) ([0-9]{1,6})", line)
        if issuer and (root / "tools" / issuer[2]).is_file():
            nested.append((issuer[2], issuer[3]))
        worker = re.fullmatch(r"worker-frame ([a-z_][a-z_0-9]*[.]py):([0-9]{1,6})", line)
        if worker and (worker[1] in PACKAGED or (root / "tools" / worker[1]).is_file()):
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
    sys.path.insert(0, str(root / "tools"))
    from fleet_cpu_events import PUBLIC
    sources = PACKAGED | {p.name for parent in ("tools", "tests") for p in (root / parent).glob("*.py")}
    frame = re.compile(r'^ *File "([^"]+)", line ([0-9]{1,6}), in ')
    error = re.compile(r"^(?:[A-Za-z_]+[.])*(ValueError|AssertionError|KeyError|"
                       r"FileNotFoundError|ImportError|RuntimeError|CalledProcessError|"
                       r"TimeoutExpired|PermissionError|AttributeError|TypeError|SyntaxError):")
    for line in stream:
        child = re.fullmatch(r"child-stage (three-transition|three-renew|four-renew|five-renew|five-rerenew|add-pc1|add-pc5) ([A-Za-z]+)", line.rstrip())
        if DB_STOP.fullmatch(line.rstrip()) or DB_SAMPLE.fullmatch(line.rstrip()):
            print(line.rstrip())
        if re.fullmatch(r"worker-observer (docker|arguments|floor|floor-(?:identity|ctime|length|links|mode|type|owner|open|missing|prior|target|repeat|version)|response|unknown)", line.rstrip()):
            print(line.rstrip())
        if line.rstrip() in {"preservation-refused " + reason for reason in PRESERVATION.values()}:
            print(line.rstrip())
        if public_child(line.rstrip()) or public_refusal(line.rstrip()):
            print(line.rstrip())
        if child and child[2] in CHILD_ERRORS:
            print(child[0])
        if PUBLIC.fullmatch(line.rstrip()) or WAL_LINE.fullmatch(line.rstrip()) or re.fullmatch(r"first-record attempt=[123] outcome=(?:RECORDED|REFUSED_(?:baseline|seal|insert)_[A-Z_]{1,50}) seconds=[0-9]+\.[0-9]{2}", line.rstrip()):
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
