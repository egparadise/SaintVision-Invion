"""One connection solely for a confirmed physical stop within a founding renewal."""
from contextlib import contextmanager
import os
import stat

import psycopg

from node_transition_approval import NODE, require, secure


def local_input():
    """Read one interactive confirmation or one anonymous pipe from the local operator."""
    import getpass
    import sys
    import warnings
    require(os.name == "posix" and os.geteuid() == 0, "installation console required")
    stream = sys.stdin.buffer
    fd = stream.fileno()
    if os.isatty(fd):
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            lines = [getpass.getpass("Installation user: "), getpass.getpass("Installation password: ")]
    else:
        info = os.fstat(fd)
        require(stat.S_ISFIFO(info.st_mode) and info.st_uid == 0
                and os.readlink("/proc/self/fd/" + str(fd)).startswith("pipe:["),
                "local anonymous pipe required")
        data = stream.read(8193)
        require(len(data) <= 8192, "installation login unavailable")
        try:
            lines = data.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            raise ValueError("installation login unavailable") from None
    require(len(lines) == 2 and all(lines) and not any("\0" in line for line in lines)
            and sum(len(line.encode("utf-8")) + 1 for line in lines) <= 8192,
            "installation login unavailable")
    return lines


def credentials(path):
    if str(path) == "-":
        return local_input()
    # Never accept a replacement server, database, service, search path or connection option.
    require(stat.S_ISREG(secure(path).lstat().st_mode), "regular login file required")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 8192,
                "private installation login required")
        lines = source.read(8193).decode("utf-8").splitlines()
        require(len(lines) == 2 and all(lines) and not any("\0" in v for v in lines),
                "installation login unavailable")
        return lines


def source(conn, state):
    scope = state["tenantId"] + "/" + state["epoch"]
    row = conn.execute("""SELECT current_database(),d.oid,inet_server_addr()::text,inet_server_port(),
        pg_get_userbyid(n.nspowner),pg_backend_pid(),current_user
        FROM pg_catalog.pg_database d,pg_catalog.pg_namespace n
        WHERE d.datname=current_database() AND n.nspname='sv_transition'""").fetchone()
    require(row, "missing installation")
    require(conn.execute("""SELECT 1 FROM sv_transition.operations o
        JOIN sv_transition.fleet_foundings f USING(operation,scope)
        WHERE o.scope=%s AND o.operation=%s AND o.digest=%s AND o.phase='complete'""",
        (scope,state["operation"],state["approvalDigest"])).fetchall() == [(1,)],
        "founding scope differs")
    return row


def admission(conn, state, stopped):
    tenant, epoch = state["tenantId"], state["epoch"]
    require(conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,)).fetchone() == (tenant,),
            "wrong tenant")
    require(conn.execute("""SELECT 1 FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        JOIN inv.tenant_controls t USING(tenant_id) CROSS JOIN inv.control_epoch e
        WHERE n.tenant_id=%s AND n.node_id=%s AND e.singleton AND e.epoch=%s
        AND n.recovery_epoch=e.epoch AND c.recovery_epoch=e.epoch AND n.status='quarantined'
        AND NOT c.enabled AND t.kill_switch""", (tenant,stopped,epoch)).fetchall() == [(1,)],
        "assignment, isolation or epoch differs")


@contextmanager
def departure_connection(args, state, journal, members, pilot):
    if getattr(args, "installation_login", None) is None:
        require(getattr(args, "stopped_node", None) is None, "unexpected stop confirmation")
        with psycopg.connect(state["adminDSN"]) as conn:
            yield conn
        return
    command = args.command
    installing = ("prepared", "staging", "staged")
    phases = {
        "authorize-renewal-departure": (*installing, "switched", "finalized"),
        "fleet-preflight": ("prepared", "staging"),
        "stage-leaf-rotation-batch": installing,
        "commit-leaf-rotation-batch": (*installing, "switched"),
        "retire-leaf-rotation-batch": ("switched", "finalized"),
    }
    require(journal["phase"] in phases.get(command, ()) and state.get("origin") == "fleet-founding"
            and getattr(args, "previous_archive", None) is None
            and getattr(args, "peer_floor_observations", None) is None
            and getattr(args, "interrupted_commit_directory", None) is None
            and NODE.fullmatch(getattr(args, "stopped_node", None) or ""),
            "installation login restricted to a founding departure")
    if command == "authorize-renewal-departure":
        require(sum(map(bool, (args.inspect, args.check, args.apply))) == 1, "ambiguous departure mode")
    else:
        require(getattr(args, "departure", None) and getattr(args, "revocations", None),
                "departure evidence required for installation login")
    stopped = args.stopped_node
    live = {n["nodeId"] for n in pilot.active_configured_nodes(state)}
    require(set(members) - live == {stopped} and live < set(members),
            "confirm the one physically stopped device")
    with _verified_session(state, stopped, lambda: credentials(args.installation_login)) as conn:
        yield conn


@contextmanager
def _verified_session(state, stopped, read_login, *, timeout=None):
    options = {} if timeout is None else {"connect_timeout": timeout}
    with psycopg.connect(state["adminDSN"], **options) as witness:
        witness.execute("SET LOCAL search_path=pg_catalog,pg_temp")
        expected = source(witness, state)
        require(witness.execute("""SELECT NOT (rolsuper OR rolbypassrls)
                FROM pg_catalog.pg_roles WHERE rolname=current_user""").fetchone() == (True,),
                "expected restricted founding login")
        user, password = read_login()
        require(user == expected[4] and user != expected[6], "wrong installation identity")
        # Reuse only the trusted endpoint. Keep the witness connected across both transactions.
        with psycopg.connect(state["adminDSN"], user=user, password=password,
                             options="-csearch_path=pg_catalog,pg_temp", **options) as conn:
            require(conn.execute("""SELECT current_user=session_user AND r.rolsuper
                AND current_setting('session_replication_role')='origin'
                AND current_setting('search_path')='pg_catalog,pg_temp'
                AND EXISTS (SELECT FROM pg_catalog.pg_stat_activity WHERE pid=%s AND datid=%s AND usename=%s)
                AND (SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton)=%s
                AND NOT EXISTS (SELECT FROM pg_catalog.pg_class WHERE oid IN
                  ('inv.nodes'::regclass,'inv.node_channels'::regclass,'inv.renewal_departures'::regclass,
                   'inv.renewal_departure_closures'::regclass) AND relowner<>r.oid)
                FROM pg_catalog.pg_roles r WHERE r.rolname=current_user""",
                (expected[5],expected[1],expected[6],expected[6])).fetchone() == (True,),
                "installation authority differs")
            require(source(conn, state)[:5] == expected[:5], "wrong database")
            del password
            admission(conn, state, stopped)
            yield conn

def publication_options(parser):
    parser.add_argument("--installation-fd", type=int)
    parser.add_argument("--stopped-node")
    parser.add_argument("--departure-id")


def publication_input(args):
    """Only the local parent supplies this pipe. Never consume a measurement frame."""
    from uuid import UUID
    import select
    import time
    fd, node, key = (getattr(args, field, None) for field in
                     ("installation_fd", "stopped_node", "departure_id"))
    if (fd, node, key) == (None, None, None):
        return None
    require(type(fd) is int and fd > 2 and os.name == "posix" and os.geteuid() == 0,
            "local publication pipe required")
    with os.fdopen(fd, "rb", buffering=0) as source:
        import fcntl
        info = os.fstat(fd)
        require(NODE.fullmatch(node or "") and key and str(UUID(key)) == key
                and stat.S_ISFIFO(info.st_mode) and info.st_uid == 0
                and os.readlink("/proc/self/fd/" + str(fd)).startswith("pipe:[")
                and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
                and all((info.st_dev, info.st_ino) != (os.fstat(i).st_dev, os.fstat(i).st_ino)
                        for i in (0, 1, 2)), "invalid publication input")
        deadline = time.monotonic() + 2
        data = bytearray()
        while True:
            left = deadline - time.monotonic()
            require(left > 0 and select.select([source], [], [], left)[0], "publication input timed out")
            part = source.read(8193 - len(data))
            if not part:
                break
            data.extend(part)
            require(len(data) <= 8192, "invalid publication input")
    try:
        lines = data.decode("utf8").split("\n")
    except UnicodeDecodeError:
        raise ValueError("invalid publication input") from None
    finally:
        data[:] = b""
    require(len(lines) == 3 and not lines[2] and all(lines[:2])
            and all(v.isprintable() for v in lines[:2]), "invalid publication input")
    return node, key, lines[:2]


@contextmanager
def publication_session(local, state, journal, members, pilot, phases):
    from node_renewal_survivors import fence
    node, key, login = local
    active = {n["nodeId"] for n in pilot.active_configured_nodes(state)}
    require(state.get("origin") == "fleet-founding" and journal["phase"] in phases
            and len(members) == 5 and len(active) == 4 and set(members) - active == {node},
            "unexpected departure cohort")
    with _verified_session(state, node, lambda: login, timeout=5) as conn:
        tenant, epoch = state["tenantId"], state["epoch"]
        fence(conn, tenant, epoch)
        rows = conn.execute("""SELECT d.authorization_id::text,d.removed_node,d.batch_sha
            FROM inv.renewal_departures d LEFT JOIN inv.renewal_departure_closures c
            USING(tenant,epoch,authorization_id)
            WHERE d.tenant=%s AND d.epoch=%s AND c.authorization_id IS NULL""",
                            (tenant, epoch)).fetchall()
        require(rows == [(key, node, journal["batchDigest"])], "current departure required")
        yield conn
