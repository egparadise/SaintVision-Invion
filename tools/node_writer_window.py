"""Check the already stopped CP writer and its PostgreSQL login sessions.

This probe neither changes a service nor proves that unknown writers do not exist.
The signed inventory is checked against stopped processes and live client sessions.
"""
from datetime import datetime
import json
import re
import subprocess

from node_transition_approval import require

FIELDS = ("Id", "State.Status", "State.Pid", "State.Running", "State.Restarting",
          "State.StartedAt", "State.FinishedAt", "RestartCount", "HostConfig.RestartPolicy.Name")


PURPOSE = "saintvision/node-writer-maintenance-window/v1"


def load_window(trust, tenant, epoch, founding_conn=None):
    from node_fixed_backup import signed_document
    from node_transition_approval import secure
    from uuid import UUID

    require(all(str(UUID(value)) == value for value in (tenant, epoch)), "invalid writer window scope")
    directory = trust / "writer-windows" / tenant / epoch
    with secure(directory / "stopped.json").open("rb") as stream:
        raw = stream.read(32769)
    signature = secure(directory / "stopped.sig").read_bytes()
    grant = signed_document(raw, signature, PURPOSE, trust)
    require(set(grant) == {"purpose", "expires", "tenant", "epoch", "writers", "logins"}
            and (grant["tenant"], grant["epoch"]) == (tenant, epoch), "writer window scope differs")
    if founding_conn is not None:
        from node_writer_evidence import inventory, logins
        require(grant["writers"] == inventory(epoch) and grant["logins"] == logins(founding_conn),
                "installed writer set changed")
    return {field: grant[field] for field in ("writers", "logins")}


def inspect_stopped(name):
    require(isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}", name),
            "invalid approved writer container name")
    fmt = "[" + ",".join("{{json ." + field + "}}" for field in FIELDS) + "]"
    result = subprocess.run(["/usr/bin/docker", "--host=unix:///var/run/docker.sock", "container",
                             "inspect", "--format", fmt, name], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=5, check=False,
                            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
    require(result.returncode == 0 and len(result.stdout) <= 4096, "writer process inspection unavailable")
    values = json.loads(result.stdout)
    require(isinstance(values, list) and len(values) == len(FIELDS), "writer inspection incomplete")
    return values


def validate_window(spec):
    require(isinstance(spec, dict) and set(spec) == {"writers", "logins"}, "writer inventory incomplete")
    writers, logins = spec["writers"], spec["logins"]
    require(isinstance(writers, dict) and writers and isinstance(logins, list) and logins
            and all(isinstance(n, str) and n for n in logins) and len(set(logins)) == len(logins),
            "writer inventory incomplete")
    for name, expected in writers.items():
        require(isinstance(expected, list) and len(expected) == len(FIELDS), "writer stop evidence incomplete")
        identity, status, pid, running, restarting, started, finished, count, policy = expected
        require(isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{64}", identity) and status == "exited" and type(pid) is int
                and pid == 0 and running is False and restarting is False and type(count) is int
                and count >= 0 and policy in ("no", "unless-stopped"), "writer is not stopped")
        times = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (started, finished)]
        require(all(t.tzinfo is not None and t.year > 1 for t in times) and times[0] < times[1],
                "writer stop timestamps unavailable")
        require(isinstance(name,str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}", name),
                "invalid writer name")


def check_window(conn, spec):
    validate_window(spec)
    logins = spec["logins"]
    for name, expected in spec["writers"].items():
        require(inspect_stopped(name) == expected, "writer restarted or was replaced; pause maintenance")
    # session_user is the actual login, unaffected by SET ROLE. Use the whole cluster:
    # a pooler in another database with the writer identity is also an unresolved path.
    row = conn.execute("SELECT session_user::text, pg_is_in_recovery(), "
                       "pg_has_role(current_user,'pg_read_all_stats','USAGE')").fetchone()
    require(row and row[0] not in logins and row[1] is False and row[2] is True,
            "independent primary database process visibility required")
    known = conn.execute("SELECT rolname::text FROM pg_roles WHERE rolcanlogin AND rolname::text=ANY(%s)",
                         (logins,)).fetchall()
    require(sorted(row[0] for row in known) == sorted(logins), "writer DB login inventory differs")
    conn.execute("SELECT pg_stat_clear_snapshot()")
    active = conn.execute("SELECT EXISTS(SELECT FROM pg_stat_activity WHERE pid <> pg_backend_pid() "
                          "AND backend_type = 'client backend' AND "
                          "(datname = current_database() OR usename::text=ANY(%s)))",
                          (logins,)).fetchone()
    require(active == (False,), "writer database session exists; pause maintenance")
    require(conn.execute("SELECT NOT EXISTS (SELECT FROM pg_catalog.pg_prepared_xacts "
                         "WHERE database=current_database())").fetchone() == (True,), "unsettled transaction")


def approved_kill(conn, tenant, epoch):
    """Pin the current consumed product kill to its tenant gate version."""
    row = conn.execute(
        "SELECT gate_version,approval_id::text FROM sv_transition.approved_kill(%s,%s) k "
        "JOIN inv.lock_approval_mode(%s) m ON m.mode='independent-two' AND k.gate_mode=m.mode "
        "AND k.gate_mode_version=m.version",
        (tenant, epoch, tenant),
    ).fetchall()
    require(len(row)==1, "current two-person kill confirmation required")
    return list(row[0])
