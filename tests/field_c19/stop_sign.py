"""The stop of the founding window, its record on the way to PC5 and back, and the way out: NB-136a, b, d, NB-258a, c, NB-263a, b.

Synthetic containers, database and names on a disposable runner. Docker, PostgreSQL 16 and the product's commands are real.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

from common import REPO, SHA, Site, note, run
from terminal import where

sys.path.insert(0, str(REPO / "tools"))
import node_writer_evidence as product  # noqa: E402

OUT, MOVE = Path("/root/stop-out"), Path(os.environ["MOVE"])
TRUST = Path("/etc/saintvision/node-transition-approval")
TENANT, EPOCH = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
STATE, CONTROL = Path("/root/stop-state"), Path("/root/stop-control")
SERVERS = ("control-plane", "worker", "observer")
WHEN = dict(zip(("step", "out", "file"), ("capture, begin, after 중 하나", "capture면 none, 나머지는 NB-136b의 OUT", "S10에서 조립하고 승인받은 founding.json의 절대 경로")))


def put(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


def timed(t, name, *args, **kw):
    begin = time.monotonic()
    out = t.ok(name, *args, **kw)
    note("SECONDS", name, "%.2f" % (time.monotonic() - begin))
    return out


def sql(text):
    return run("docker", "exec", "saintvision-postgres", "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "saintvision", "-X", "-v", "ON_ERROR_STOP=1", "-Atc", text)


SCHEMA = f"""
CREATE SCHEMA inv; CREATE SCHEMA sv_transition;
CREATE TABLE public.alembic_version(version_num text); INSERT INTO public.alembic_version VALUES ('0091_single_operator_approval');
CREATE TABLE inv.control_epoch(singleton bool, epoch uuid); INSERT INTO inv.control_epoch VALUES (true, '{EPOCH}');
CREATE TABLE inv.tenant_controls(tenant_id text, kill_switch bool); INSERT INTO inv.tenant_controls VALUES ('{TENANT}', true);
CREATE TABLE inv.nodes(tenant_id text, node_id text); INSERT INTO inv.nodes VALUES ('{TENANT}', 'old-one');
CREATE TABLE inv.resources(tenant_id text, resource_id text, node_id text);
CREATE TABLE inv.resource_leases(tenant_id text, resource_id text, released_at timestamptz);
CREATE TABLE inv.execution_sessions(tenant_id text, node_id text, node_state text);
CREATE TABLE inv.execution_deliveries(tenant_id text, node_id text, phase text);
CREATE TABLE inv.tool_claims(tenant_id text, node_id text, command_id text, claim_id text, project_id text, run_id text);
CREATE TABLE inv.node_stop_receipts(tenant_id text, command_id text, claim_id text);
CREATE TABLE inv.runs(tenant_id text, project_id text, run_id text, state text);
CREATE TABLE sv_transition.operations(operation text, scope text); CREATE TABLE sv_transition.fleet_foundings(operation text);
CREATE FUNCTION sv_transition.approved_kill(uuid, uuid) RETURNS TABLE(gate_version int, approval_id uuid) LANGUAGE sql AS 'SELECT 1, $1';
CREATE ROLE inv_kernel; CREATE ROLE inv_app; CREATE ROLE inv_renewal_worker;
CREATE ROLE synthetic_api LOGIN IN ROLE inv_app; CREATE ROLE synthetic_kernel LOGIN IN ROLE inv_kernel;
"""


def stand_ins():
    """Real containers with the names, labels and restart rule of the product's compose file; no product program inside."""
    image, secret = os.environ["STAND_IN"], secrets.token_hex(20)
    CONTROL.mkdir(mode=0o755)
    run("docker", "run", "-d", "--name", "saintvision-postgres", "-p", "127.0.0.1:5432:5432", "-e", "POSTGRES_PASSWORD=" + secret, "-e", "POSTGRES_DB=saintvision", image)
    wait = 'trap "exit 0" TERM; while :; do sleep 0.2; done'
    run("docker", "run", "-d", "--name", "saintvision-minio", "--entrypoint", "sh", image, "-c", wait)
    for name in SERVERS:
        labels = [x for k, v in dict(project="synthetic", service=name, oneoff="False", **{"container-number": "1", "config-hash": "0" * 64}).items() for x in ("--label", f"com.docker.compose.{k}={v}")]
        health = [] if name == "worker" else ["--health-cmd", f"test ! -e /control/{name}-sick", "--health-interval", "1s", "--health-retries", "2"]
        run("docker", "run", "-d", "--name", "saintvision-" + name, "--restart", "unless-stopped", "-v", f"{CONTROL}:/control:ro", *labels, *health, "--entrypoint", "sh", image, "-c", wait)
    for _ in range(60):
        try:
            sql("SELECT 1")
            break
        except subprocess.CalledProcessError:
            time.sleep(1)
    sql(SCHEMA)
    STATE.mkdir(mode=0o700)
    put(STATE / "admin.dsn", f"host=127.0.0.1 port=5432 dbname=saintvision user=postgres password={secret}".encode())
    needed = sorted(set(re.findall(r"\$\{([A-Z0-9_]+):\?", (REPO / "docker-compose.prod.yml").read_text("utf-8"))))
    return put(STATE / "server.env", ("INV_RELEASE_COMPOSE_PROJECT=synthetic\n" + "".join(f"{n}=synthetic-{n.lower().replace('_', '-')}\n" for n in needed)).encode()), secret


def running():
    return {n.removeprefix("saintvision-") for n in run("docker", "ps", "--format", "{{.Names}}").split()} & set(SERVERS)


def ends(path, minutes, **change):
    at = datetime.now(timezone.utc) + timedelta(minutes=minutes, seconds=20)
    return put(path, json.dumps({**dict(tenant=TENANT, epoch=EPOCH, expires=at.isoformat()), **change}).encode())


def look(step, founding, out="none"):
    return {WHEN["step"]: step, "조직 UUID": TENANT, "복구 세대 UUID": EPOCH, WHEN["file"]: founding, WHEN["out"]: out}


def begun(on):
    sql(f"INSERT INTO sv_transition.operations VALUES ('synthetic', '{TENANT}/{EPOCH}')" if on else "DELETE FROM sv_transition.operations")


def envelope(text):
    lines = re.search(r"아래 줄부터\n(.*?)\n----- 위 줄까지", text, re.S)[1]
    head, *rows = lines.split("\n")
    body = "".join(rows)
    assert head == f"SVSTOP1 {len(body)} {hashlib.sha256(body.encode()).hexdigest()}" and all(len(x) == 64 for x in rows[:-1]) and max(map(len, lines.split("\n"))) <= 79
    return lines


def show(t, raw, name):
    """The largest record the product's tool takes, and the real one, go the same way."""
    folder = Path("/root") / name
    folder.mkdir(mode=0o700)
    put(folder / "stopped.json", raw)
    return envelope(t.ok("NB-258a", {"NB-136b의 OUT": folder, "NB-136b가 낸 해시": hashlib.sha256(raw).hexdigest()}, "위 줄까지"))


def make():
    env, secret = stand_ins()
    (TRUST / "x").mkdir(mode=0o700, parents=True)
    (TRUST / "x").rmdir()
    TRUST.chmod(0o700)
    OUT.mkdir(mode=0o700)
    box = Path("/root/stop-times")
    box.mkdir(mode=0o700)
    long, short = ends(box / "long", 200), ends(box / "short", 74)
    with Site(pc3=True, hide=[secret]) as t:
        t.no("the server still runs", "NB-263a", look("capture", long), "서버가 켜져 있습니다", 2)
        stop = {"지금 서버를 켤 때 쓴 환경 파일의 절대 경로": env, "위 네 가지를 모두 확인했으면 YES": "YES"}
        ids = re.search(r"STOPPED_IDS ([0-9a-f]{64})", timed(t, "NB-136a", stop, "FOUNDING_STOP_DONE"))[1]
        assert running() == set()
        timed(t, "NB-263a", look("capture", long), "GO 마지막 시각")
        t.no("74 minutes before the record", "NB-263a", look("capture", short), "GIVE_UP", 5)
        t.no("another organisation's document", "NB-263a", look("capture", ends(box / "other", 200, tenant=EPOCH)), "다른 조직", 1)
        t.no("no time in it", "NB-263a", look("capture", ends(box / "bare", 200, expires="2027-01-01T00:00:00")), "다른 조직", 1)
        t.no("a folder when there is no record yet", "NB-263a", look("capture", long, OUT), "WHEN은", 2)
        t.no("no record before the founding", "NB-263a", look("begin", long, OUT), "파일이 아닙니다", 2)
        begun(True)
        t.no("the founding has begun", "NB-263a", look("capture", long), "begin이 이미 기록", 4)
        begun(False)
        capture = {"조직 UUID": TENANT, "admin.dsn이 있는 보호된 상태 폴더의 절대 경로": STATE, "새로 만든 빈 보호 폴더의 절대 경로": OUT}
        pin = re.search(r"capture OK ([0-9a-f]{64})", timed(t, "NB-136b", capture, "capture OK"))[1]
        raw = (OUT / "stopped.json").read_bytes()
        timed(t, "NB-263a", look("begin", long, OUT), "GO 마지막 시각")
        for label, plan, record, wanted, code in (("the record is short, the document is not", 76, 44, "REDO_EVIDENCE", 3), ("both are short", 74, 44, "GIVE_UP", 5),
                                                  ("the document is short", 59, 50, "GIVE_UP", 5), ("the record is over", 200, -1, "REDO_EVIDENCE", 3)):
            (box / "ev").mkdir(mode=0o700, exist_ok=True)
            ends(box / "ev/stopped.json", record)
            t.no(label, "NB-263a", look("begin", ends(box / "plan", plan), box / "ev"), wanted, code)
        t.no("nothing has begun", "NB-263a", look("after", long, OUT), "begin의 기록이 없습니다", 2)
        begun(True)
        t.no("do not begin again", "NB-263a", look("begin", long, OUT), "after로 바꿔", 4)
        for label, plan, record, wanted, code in (("the record is over after the founding began", 5, -1, "REDO_EVIDENCE", 3), ("the document is over", -1, 5, "EXPIRED", 6), ("both are over", -1, -1, "EXPIRED", 6)):
            ends(box / "ev/stopped.json", record)
            t.no(label, "NB-263a", look("after", ends(box / "plan", plan), box / "ev"), wanted, code)
        ends(box / "ev/stopped.json", 5)
        t.ok("NB-263a", look("after", ends(box / "plan", 5), box / "ev"), "CONTINUE")
        begun(False)
        ends(box / "ev/stopped.json", 46)
        t.ok("NB-263a", look("begin", ends(box / "plan", 61), box / "ev"), "GO 마지막 시각")
        values = {"NB-136b의 OUT": OUT, "NB-136b가 낸 해시": pin}
        t.no("another record", "NB-258a", {**values, "NB-136b가 낸 해시": "0" * 64}, "원문 해시가 다릅니다")
        t.no("no record", "NB-258a", {**values, "NB-136b의 OUT": "/root/none"}, "파일이 아닙니다")
        lines = envelope(timed(t, "NB-258a", values, "위 줄까지"))
        doc = json.loads(raw)
        while len(product.canonical(doc)) < 32600:
            doc["logins"].append(secrets.token_hex(31))
        big = product.canonical(doc)
        product.checked(big)
        for name, text in dict(lines=lines, pin=pin, big=show(t, big, "stop-big")).items():
            (MOVE / name).write_text(text)
        (MOVE / "big-pin").write_text(hashlib.sha256(big).hexdigest())
        (MOVE / "stopped.json").write_bytes(raw)  # the next runner stands in for the same PC3
        note("FACT record", len(raw), "bytes in", lines.count("\n") + 1, "lines; the largest", len(big), "bytes in", (MOVE / "big").read_text().count("\n") + 1, "lines")
        back_on(t, raw, stop, ids, secret)


def back_on(t, raw, stop, ids, secret):
    """The way out from the stopped state, and the end of the old record."""
    import psycopg
    pinned = "NB-136a가 낸 STOPPED_IDS 64자"
    nb, who, yes = "NB-263b", {"조직 UUID": TENANT, pinned: ids}, dict(target="GIVE-UP")
    dsn = (STATE / "admin.dsn").read_text()
    spec = {k: json.loads(raw)[k] for k in ("writers", "logins")}
    with psycopg.connect(dsn) as conn:
        product.window.check_window(conn, spec)
    note("FACT the record holds while the servers stay off")

    def refused(label, wanted, code, before, after):
        sql(before)
        t.no(label, nb, who, wanted, code)
        sql(after)
        assert running() == set(), label
    begun(True)
    t.no("the founding has begun", nb, who, "begin이 이미 기록", 4)
    begun(False)
    refused("assignment is open", "켜도 되는 상태가 아닙니다", 3, "UPDATE inv.tenant_controls SET kill_switch=false", "UPDATE inv.tenant_controls SET kill_switch=true")
    refused("an unfinished run", "켜도 되는 상태가 아닙니다", 3, "INSERT INTO inv.runs(state) VALUES ('draft')", "DELETE FROM inv.runs")
    refused("another schema", "켜도 되는 상태가 아닙니다", 3, "UPDATE public.alembic_version SET version_num='0074_device_withdrawal'", "UPDATE public.alembic_version SET version_num='0091_single_operator_approval'")
    t.no("another organisation", nb, {**who, "조직 UUID": EPOCH}, "켜도 되는 상태가 아닙니다", 3)
    key = f"SELECT pg_advisory_xact_lock(hashtextextended('{TENANT}/{EPOCH}',0))"  # the product's own, lock_scope
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT 1")
        t.no("a stranger in the database", nb, who, "DB 접속이 1개", 3)
        conn.execute(key)
        t.no("a founding holds its lock", nb, who, "DB 잠금을 쥐고", 3)
    sql("INSERT INTO sv_transition.fleet_foundings VALUES ('synthetic')")
    t.no("another founding table has a row", nb, who, "sv_transition.fleet_foundings", 4)
    sql("DELETE FROM sv_transition.fleet_foundings")
    folder = Path("/etc/saintvision/founding-server")
    folder.mkdir(mode=0o700)
    (folder / "private-state.json").symlink_to("/nowhere")
    t.no("the server folder says a founding began", nb, who, "private-state.json", 4)
    (folder / "private-state.json").unlink()
    with subprocess.Popen(["sh", "-c", "sleep 300; true", "node_fleet_founding.py"]) as busy:
        t.no("the founding command runs, not connected yet", nb, who, "창설 명령이 돌고 있거나", 3)
        busy.kill()
    t.no("another set of containers", nb, {**who, pinned: "0" * 64}, "NB-136a가 멈춘 컨테이너가 아닙니다", 3)
    run("docker", "rename", "saintvision-worker", "aside")
    run("docker", "create", "--name", "saintvision-worker", os.environ["STAND_IN"])
    t.no("a container with the same name only", nb, who, "NB-136a가 멈춘 컨테이너가 아닙니다", 3)
    run("docker", "rm", "saintvision-worker")
    run("docker", "rename", "aside", "saintvision-worker")
    # Everything was in order when the question appeared; then the founding went on in another window.
    def during(act):
        return lambda number: (act(), "GIVE-UP " + number)[1]
    t.no("the founding began while the person read the question", nb, who, "begin이 이미 기록", 4, answer=during(lambda: begun(True)))
    begun(False)
    held = []
    t.no("the founding took its lock while the person read the question", nb, who, "DB 잠금을 쥐고", 3, answer=during(lambda: held.append(psycopg.connect(dsn)) or held[0].execute(key)))
    held[0].close()
    assert running() == set()
    run("docker", "stop", "saintvision-minio")
    t.no("the store is off", nb, who, "saintvision-minio가 꺼져", 2)
    run("docker", "start", "saintvision-minio")
    t.no("the person does not agree", nb, who, "대상이나 번호가 다릅니다", 2, target="PC3")
    assert running() == set()

    def arrives(name):
        """Someone connects while the block waits for this server; only then does the server become healthy."""
        sick = CONTROL / (name + "-sick")
        sick.touch()

        def come():
            for _ in range(300):
                if name in running():
                    return psycopg.connect(dsn)
                time.sleep(0.2)
            raise AssertionError("not started: " + name)
        with ThreadPoolExecutor(1) as pool:
            there = pool.submit(come)
            there.add_done_callback(lambda _: sick.unlink())
            t.no("a stranger comes while the block waits for " + name, nb, who, "DB 접속이 1개", 3, **yes)
            there.result().close()
    arrives("control-plane")
    assert running() == {"control-plane"}, "a server was started beside the stranger"
    run("docker", "stop", "saintvision-control-plane")
    (CONTROL / "control-plane-sick").touch()
    t.no("the API does not become healthy", nb, who, "90초 안에 정상이 되지", 1, limit=200, **yes)
    assert running() == {"control-plane"}
    run("docker", "stop", "saintvision-control-plane")
    slow = Path("/root/slow-bin")  # Docker answers, but each look at the containers takes seven seconds once a server was started
    slow.mkdir(mode=0o700)
    (slow / "docker").write_text('#!/bin/sh\n[ "$1" != start ] || touch /root/slow-bin/on\n[ "$1" != inspect ] || [ ! -e /root/slow-bin/on ] || sleep 7\nexec /usr/bin/docker "$@"\n')
    (slow / "docker").chmod(0o700)
    t.paste("PATH=/root/slow-bin:$PATH; hash -r")
    began = time.monotonic()
    t.no("the API does not become healthy and Docker is slow", nb, who, "90초 안에 정상이 되지", 1, limit=300, **yes)
    took = time.monotonic() - began
    t.paste("PATH=${PATH#/root/slow-bin:}; hash -r")
    assert (slow / "on").exists() and 88 < took < 105, took
    note("FACT the wait ends after 90 seconds also with a slow Docker")
    assert running() == {"control-plane"}
    begun(True)
    t.no("only the API is back, and a founding has begun", nb, who, "begin이 이미 기록", 4)
    begun(False)
    (CONTROL / "control-plane-sick").unlink()
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT 1")
        t.no("only the API is back, and a stranger is there", nb, who, "DB 접속이 1개", 3)
    assert running() == {"control-plane"}
    arrives("observer")
    assert running() == set(SERVERS)
    run("docker", "stop", "saintvision-worker", "saintvision-observer")
    home = json.loads(run("docker", "inspect", "saintvision-postgres"))[0]["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
    run("docker", "exec", "-d", "-e", "PGPASSWORD=" + secret, "saintvision-control-plane", "psql", "-h", home, "-U", "postgres", "-d", "saintvision", "-c", "SELECT pg_sleep(600)")
    for _ in range(50):
        if sql("SELECT count(*) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(600)' AND pid<>pg_backend_pid()") == "1":
            break
        time.sleep(0.1)
    else:
        raise AssertionError("the API's own connection did not appear")
    note("FACT the API that is back has its own connection")
    t.ok(nb, who, "SERVER_BACK_ON", **yes)
    assert running() == set(SERVERS)
    t.ok(nb, who, "SERVER_BACK_ON", **yes)
    t.ok("NB-136a", stop, "FOUNDING_STOP_DONE")
    # A query still at work outlives the container that asked for it; its address no longer belongs to one of the three.
    left = "FROM pg_stat_activity WHERE query LIKE '%pg_sleep(600)' AND pid<>pg_backend_pid()"
    assert sql("SELECT count(*) " + left) == "1", "the query of the stopped API is not there"
    t.no("a query of the stopped API is still at work", nb, who, "DB 접속이 1개", 3)
    assert running() == set()
    assert sql("SELECT pg_terminate_backend(pid, 10000) " + left) == "t"
    timed(t, nb, who, "SERVER_BACK_ON", **yes)
    t.ok("NB-136a", stop, "FOUNDING_STOP_DONE")
    with psycopg.connect(dsn) as conn:
        try:
            product.window.check_window(conn, spec)
        except ValueError as error:
            assert "restarted" in str(error), error
            note("REFUSED the product's own check, the old record after a restart")
        else:
            raise AssertionError("the old record still counts")


def sealed(raw):
    text = base64.b64encode(raw).decode()
    return f"SVSIG1 {len(text)} {hashlib.sha256(text.encode()).hexdigest()}\n{text[:64]}\n{text[64:]}"


def place():
    raw, pin, sig = (MOVE / "stopped.json").read_bytes(), (MOVE / "pin").read_text(), (MOVE / "sig").read_text()
    head, first, last = sig.split("\n")
    signature = base64.b64decode(first + last)
    assert sealed(signature) == sig
    OUT.mkdir(mode=0o700)
    put(OUT / "stopped.json", raw)
    TRUST.mkdir(mode=0o700, parents=True)
    for name in ("operator.pub", "operator.spki-sha256"):
        put(TRUST / name, (MOVE / name).read_bytes())
    pc3 = Site(pc3=True)
    slot = "NB-258b가 낸 세 줄"
    values = {"NB-136b의 OUT": OUT, "NB-136b가 낸 해시": pin, slot: sig}
    install = {"조직 UUID": TENANT, "복구 세대 UUID": EPOCH, "NB-136b의 OUT": OUT, "NB-136b가 낸 해시": pin}
    pc3.no("another record", "NB-258c", {**values, "NB-136b가 낸 해시": "0" * 64}, "원문 해시가 다릅니다")
    wrong = bytes([signature[0] ^ 1]) + signature[1:]
    for label, bad in (("one letter short", sig[:-1]), ("a line in two", f"{head}\n{first[:30]}\n{first[30:]}\n{last}"), ("the two lines as one", f"{head}\n{first}{last}"),
                       ("a space at the end", sig + " "), ("a space inside", f"{head}\n{first[:10]} {first[11:]}\n{last}"), ("an empty line at the end", sig + "\n"),
                       ("no first line", f"{first}\n{last}"), ("letters of another signature", head + "\n" + sealed(wrong).split("\n", 1)[1]),
                       ("another length", sig.replace("SVSIG1 88", "SVSIG1 87"))):
        pc3.no(label, "NB-258c", {**values, slot: bad}, "나뉘었거나 잘렸거나", 2)
        assert {p.name for p in OUT.iterdir()} == {"stopped.json"}, label
    pc3.no("no signature yet", "NB-136d", install, "파일이 아닙니다")
    pc3.cut("NB-258c", values)
    assert not (OUT / "stopped.sig").exists()
    pc3.ok("NB-258c", {**values, slot: sealed(wrong)}, "STOP_SIGNATURE_PLACED")
    pc3.no("a signature that does not verify", "NB-136d", install)
    pc3.no("another signature is there", "NB-258c", values, "다른 서명이 이미 있습니다")
    (OUT / "stopped.sig").unlink()
    same = put(Path("/root/same.sig"), signature)
    (OUT / "stopped.sig").symlink_to(same)
    pc3.no("a link to the same signature", "NB-258c", values, "보통 파일이 아닙니다", 2)
    (OUT / "stopped.sig").unlink()
    os.link(same, OUT / "stopped.sig")
    pc3.no("a second name of the same file", "NB-258c", values, "보통 파일이 아닙니다", 2)
    same.unlink()
    (OUT / "stopped.sig").chmod(0o644)
    pc3.no("others can read it", "NB-258c", values, "보통 파일이 아닙니다", 2)
    (OUT / "stopped.sig").unlink()
    timed(pc3, "NB-258c", values, "STOP_SIGNATURE_PLACED")
    pc3.ok("NB-258c", values, "STOP_SIGNATURE_PLACED")
    assert (OUT / "stopped.sig").stat().st_mode & 0o777 == 0o600
    timed(pc3, "NB-136d", install, "STOP_EVIDENCE_READY writers=3")


with where():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0 and not OUT.exists() and len(SHA) == 40
    dict(make=make, place=place)[sys.argv[1]]()
    note("stop", sys.argv[1], "PASS")
