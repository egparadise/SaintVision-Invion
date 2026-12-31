"""Hosted-only release test. No manual recovery or calls to the observer.

Only the deliberately held services are started by the fixture. Timings
measure first observations, not deadlines for the individual services.
"""

import os
import subprocess
import time
import sys
from datetime import datetime, timezone
import psycopg
import httpx


def run(*a):
    return subprocess.check_output(a, text=True, stderr=subprocess.DEVNULL, timeout=100).strip()


def setup(tmp, tenant, node, epoch, profile, image, addr, port, dsn):
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("Requires an isolated GitHub-hosted VM")
    (tmp / "alarm.dsn").write_text(dsn)
    (tmp / "alarm.tenant").write_text(tenant)
    # Use the paths in the installed alarm timer, with disposable credentials.
    root = "/opt/saintvision"
    run("sudo", "mkdir", "-p", root + "/current", "/etc/saintvision")
    run("sudo", "cp", "-r", "tools", "tests", "src", "services", root + "/current/")
    run("sudo", "chmod", "-R", "go-w,a+rX", root + "/current")
    run("sudo", "chmod", "755", root)
    run("sudo", "ln", "-s", sys.prefix, root + "/venv")
    for f in ("alarm.dsn", "alarm.tenant"):
        run("sudo", "install", "-m600", tmp / f, "/etc/saintvision/" + f)
    for suffix in ("service", "timer"):
        run(
            "sudo",
            "install",
            "-m644",
            "deploy/release/sv-alarm-check." + suffix,
            "/etc/systemd/system/",
        )
    # The runner owns /opt. Boot pins and the supervisor require root-only ancestors.
    run("sudo", "install", "-d", "-m755", "/var/lib/sv-order-tools")
    run("sudo", "cp", "-r", "tools", "tests", "/var/lib/sv-order-tools/")
    run("sudo", "chmod", "-R", "go-w", "/var/lib/sv-order-tools")
    root = "/var/lib/sv-order-tools"
    subprocess.run(
        [
            "sudo",
            "env",
            "SV_HOSTED_ORDER=1",
            "PYTHONPATH=" + root + "/tools",
            sys.executable,
            root + "/tests/order_node.py",
            tmp,
            tenant,
            node,
            epoch,
            profile,
            image,
            addr,
            str(port),
        ],
        check=True,
    )


def probe(certs, dsn, node, api):
    subprocess.run(["bash", "tests/order_timers.sh"], check=True)
    names = ["postgres", "minio", "worker", "control-plane", "observer", "web"]

    def docker(*a):
        return run("docker", *a)

    def stamp():
        return docker(
            "inspect",
            "-f",
            "{{.State.StartedAt}}",
            *["saintvision-" + n for n in names],
            "order-node",
        ).splitlines()

    def url(host, path):
        return run(
            "curl",
            "--noproxy",
            "*",
            "--max-time",
            "2",
            "-fsS",
            "--cacert",
            certs / "ca.crt",
            "--resolve",
            host + ":443:127.0.0.1",
            "https://" + host + path,
        )

    assert docker("info", "-f", "{{.LiveRestoreEnabled}}") == "false"
    for case, delay, held in [
        ("all", 0, []),
        ("node-first", 20, ["control-plane", "worker", "observer"]),
        ("db-late", 125, ["postgres"]),
    ]:
        old = stamp()
        if held:
            docker("stop", *["saintvision-" + n for n in held])
        start = time.monotonic()
        utc = datetime.now(timezone.utc)
        results = {}

        def elapsed():
            return time.monotonic() - start

        def note(k):
            if k not in results:
                if (
                    k == "heartbeat"
                    and (datetime.now(timezone.utc) - fresh_after).total_seconds() > 60
                ):
                    raise TimeoutError("missing fresh Node signal")
                results[k] = round(elapsed(), 3)
                print("ORDER", case, k, results[k], flush=True)

        run("sudo", "systemctl", "restart", "docker.service")
        note("docker")
        fresh_after = datetime.now(timezone.utc)
        for name in held:
            assert docker("inspect", "-f", "{{.State.Running}}", "saintvision-" + name) == "false"
        if case == "db-late":
            run(
                "sudo",
                "systemctl",
                "enable",
                "--now",
                "sv-alarm-check.timer",
                "sv-upload-writer.timer",
                "sv-upload-maintain.timer",
            )
        released = not held
        expected = {
            "db",
            "heartbeat",
            "cp443",
            "worker-threads",
            "control-plane",
            "observer",
            "node",
            "storage",
            "portal",
            "api-fresh",
        }
        if case == "db-late":
            expected.update(
                [
                    "alarm-unknown",
                    "alarm-evaluated",
                    "writer-success",
                    "maintain-failure",
                    "maintain-success",
                ]
            )
        # The outer timeout guards a hung test. Exercise two full minute ticks
        # without Postgres, then allow several more ticks for recovery.
        while elapsed() < delay + 300:
            if not released and elapsed() >= delay:
                assert "node" in results
                if case == "db-late":
                    assert {"alarm-unknown", "maintain-failure"} <= results.keys()
                fresh_after = datetime.now(timezone.utc)
                docker("start", *["saintvision-" + n for n in held])
                released = True
                note("fixture-release")

            def check(k, fn):
                try:
                    if k not in results and fn():
                        note(k)
                except (
                    subprocess.SubprocessError,
                    psycopg.Error,
                    AssertionError,
                    httpx.TransportError,
                ):
                    pass

            check(
                "node",
                lambda: docker("inspect", "-f", "{{.State.Running}}", "order-node") == "true"
                and stamp()[-1] != old[-1],
            )
            check(
                "storage",
                lambda: run(
                    "curl", "-fsS", "--max-time", "1", "http://127.0.0.1:9000/minio/health/live"
                )
                == "",
            )
            check("portal", lambda: "<html" in url("portal.sv.lan", "/").lower())
            if case == "db-late":
                logs = run(
                    "sudo",
                    "journalctl",
                    "-u",
                    "sv-alarm-check.service",
                    "--since",
                    "@" + str(int(utc.timestamp())),
                    "-o",
                    "cat",
                    "--no-pager",
                )
                if '"status":"unknown"' in logs:
                    note("alarm-unknown")
                if released and '"evaluatedAt"' in logs and "Deactivated successfully" in logs:
                    note("alarm-evaluated")
                for task in ("writer", "maintain"):
                    unit = "sv-upload-" + task + ".service"
                    rows = run(
                        "sudo",
                        "journalctl",
                        "-u",
                        unit,
                        "--since",
                        "@" + str(int(utc.timestamp())),
                        "-o",
                        "cat",
                        "--no-pager",
                    )
                    if "Failed with result" in rows:
                        note(task + "-failure")
                    if "Deactivated successfully" in rows:
                        note(task + "-success")
            if released:

                def db():
                    with psycopg.connect(dsn, connect_timeout=2) as c:
                        note("db")
                        c.execute(
                            "select set_config('inv.tenant_id',%s,true)",
                            (os.environ["FIXTURE_TENANT"],),
                        )
                        return (
                            c.execute(
                                "select count(*) from inv.nodes where status='online' and node_id=%s and heartbeat_at>%s",
                                (node, fresh_after),
                            ).fetchone()[0]
                            == 1
                        )

                check("heartbeat", db)
                check("cp443", lambda: bool(url("cp.sv.lan", "/readyz")))
                check(
                    "worker-threads",
                    lambda: int(docker("inspect", "-f", "{{.State.Pid}}", "saintvision-worker")) > 0
                    and int(
                        run(
                            "sudo",
                            "ps",
                            "-o",
                            "nlwp=",
                            "-p",
                            docker("inspect", "-f", "{{.State.Pid}}", "saintvision-worker"),
                        )
                    )
                    >= 9,  # main + two execution + five control + renewal
                )
                for n in ("control-plane", "observer"):
                    check(
                        n,
                        lambda: docker(
                            "inspect", "-f", "{{.State.Health.Status}}", "saintvision-" + n
                        )
                        == "healthy",
                    )
                if "heartbeat" in results:
                    check(
                        "api-fresh",
                        lambda: any(
                            r["nodeId"] == node
                            and r["status"] == "active"
                            and datetime.fromisoformat(r["lastHeartbeatAt"].replace("Z", "+00:00"))
                            > fresh_after
                            for r in api("GET", "nodes")["items"]
                        ),
                    )
                if "heartbeat" not in results:
                    assert (
                        datetime.now(timezone.utc) - fresh_after
                    ).total_seconds() <= 60, "missing fresh Node signal"
                if expected <= results.keys():
                    break
            time.sleep(0.6)
        assert expected <= results.keys(), (case, sorted(expected - results.keys()))
        # AC-07 loss is measured by the real browser against lastHeartbeatAt
        # in release_journey.py, after worker delivery has also been proven.

        assert all(a != b for a, b in zip(old, stamp(), strict=True))
        if case == "db-late":
            with psycopg.connect(dsn) as c:
                c.execute(
                    "select set_config('inv.tenant_id',%s,true)", (os.environ["FIXTURE_TENANT"],)
                )
                assert (
                    c.execute(
                        "select count(*) from inv.user_upload_limits where maintenance_at>%s",
                        (utc,),
                    ).fetchone()[0]
                    == 1
                )
                note("maintenance-db-confirmed")

        # Let Docker arm restart policies before the next interruption.
        time.sleep(11)
