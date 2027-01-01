"""Paste NB-60 to NB-69b and NB-57b, unchanged, on the disposable five-node fleet.

Every answer comes from the packaged tools, real containers, systemd, PostgreSQL and, for node4, a
pinned loopback SSH account. Only the site's people are played here: they copy files and sign.
"""
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

sys.path[:0] = [os.environ["FIELD_PRODUCT"] + "/tests", os.environ["FIELD_PRODUCT"] + "/tools"]
from terminal import Terminal, block, expect, last_json, note, where  # noqa: E402

UNIT = "saintvision-node.service"
REASON = "synthetic field block check"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def systemd(question):
    return subprocess.run(["systemctl", question, UNIT], capture_output=True, text=True).stdout.strip()


class Node:
    """One fixed node, its owner, its operator and the control host, each in a separate terminal."""

    def __init__(self, request, cycle, slot, cohort):
        from fixed_renewal_interruptions import Scenario
        self.s = Scenario(request, slot, cycle.bundle, cycle.output)
        self.request, self.cycle, self.slot, self.cohort = request, cycle, slot, cohort
        self.state, self.home, self.old = cycle.state, self.s.home, self.s.root
        self.new = self.old.with_name(slot + "-storage")
        self.new.mkdir(mode=0o700)
        self.normal = self.home / "normal"
        self.password = conninfo_to_dict(self.s.dsn)["password"]
        self.case = self.home / ("evidence-" + slot)
        self.site = self.home / (slot + "-site.json")
        self.retire = None
        self.sha = None
        self.cid = None
        self.private = self.home / ("field-private-" + slot)
        self.private.mkdir(mode=0o700)

    # -- terminals -----------------------------------------------------------------------------
    def common(self):
        return {"후보 저장소 폴더": self.request["repository"], "최종 승인 SHA 40자": os.environ["FIELD_SHA"],
                "비공개 작업 폴더": self.private}

    def start(self):
        t = Terminal("/", hide=(self.password,))
        t.helper("T0")
        text = block("T1", self.common()).replace("/opt/saintvision/venv/bin/python", sys.executable)
        code, out, _ = t.paste(text)
        assert code == 0 and "중단" not in out and "PYTHON_BIN=" in out, out
        return t

    def names(self, **changes):
        keep = self.home / "field-protected"
        folders = {"DB 자료 폴더": keep / "db", "WAL 실제 폴더": keep / "wal", "백업 폴더": keep / "backup",
                   "증거 폴더": keep / "evidence", "키 폴더": keep / "keys", "설정 폴더": keep / "conf"}
        for folder in folders.values():
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return {"현재 역할 PC의 hostname 출력": socket.gethostname(), "대상 노드 번호": self.s.identity,
                "독립 도구 체크아웃": os.environ["FIELD_TOOLS"], "승인 패키지 폴더": self.normal,
                "승인 패키지 목록 SHA256": sha(self.normal / "manifest.json"), "기존 작업 폴더": self.old,
                "새 작업 폴더": self.new, "비밀이 없는 작업 사유": REASON, "PC3 전용 설정 파일": self.site,
                "PC3의 이번 노드 전용 증거 폴더": self.case, **folders, **changes}

    def node_terminal(self, **changes):
        t = self.start()
        t.helper("NB-60", self.names(**changes), "ENROLL_HELPERS_DEFINED")
        return t

    def control_terminal(self, **changes):
        t = self.start()
        t.helper("T2", {"대조한 정기갱신 패키지 폴더": self.normal, "state 폴더": self.state,
                        "이번 묶음 폴더": self.home / "batches/five-renew"}, "BUNDLE=")
        t.helper("P", wanted="GUARD_P_OK")
        t.helper("NB-60", self.names(**changes), "ENROLL_HELPERS_DEFINED")
        return t

    def on(self, where, name, label, code, *words, values=(), asked=None, changes=None, **answers):
        with (self.node_terminal if where == "node" else self.control_terminal)(**(changes or {})) as t:
            answers.setdefault("target", self.s.identity)
            if where == "control":
                answers.setdefault("dsn", self.s.dsn)
            out = expect(f"{self.slot} {name} {label}", t.paste(block(name, values), limit=240, **answers),
                         code, *words, asked=asked)
            assert not t.closed
            return out

    # -- the owner and the fixture around the blocks --------------------------------------------
    def prepare(self):
        """Serving supervisor first, as NB-10a to NB-10c leave it."""
        from five_fleet_measurements import measure
        from five_fleet_storage import admit
        from inv.db import Database
        from inv.node_transport import NodeTLSClient
        from inv.observation import NodeObservation
        from inv.tooling import NodePrincipal
        s, state = self.s, self.state
        login, password = "fixture_field_" + self.request["runId"] + "_" + self.slot, secrets.token_urlsafe(32)
        with psycopg.connect(s.dsn) as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
                sql.Identifier(login), sql.Literal(password)))
        self.db = Database(make_conninfo(s.dsn, user=login, password=password),
                           recovery_epoch=self.request["epoch"])
        self.node = NodePrincipal(s.tenant, s.identity)
        self.observer = NodeObservation(self.db, NodeTLSClient(
            ca_file=state / "ca.pem", certificate_file=state / "control-cert.pem",
            key_file=state / "control-key.pem"))
        previous = json.loads((s.home / "batches/five-renew/batch.json").read_bytes())
        self.retire = state / "leaf-rotation-finalized" / (previous["batchId"] + ".json")
        self.previous = json.loads((self.old / "initial-created-start.done").read_bytes())["previous"]
        self.fingerprint = measure(self.request)[0][self.slot].certificate_sha256
        self.container = json.loads((self.old / "fixed-host.json").read_bytes())["container"]
        admit(s, self.previous, self.fingerprint, self.observer, self.db, self.node)

    def register(self, connection):
        from five_fleet_storage import configure_site
        from node_contribution_enrollment import SOURCE
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from saintvision.services.storage import ContributionInput, register_contribution
        s, owner = self.s, self.cohort.owner
        if not self.cohort.ready:
            with psycopg.connect(s.dsn) as conn:
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
                conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'field') "
                             "ON CONFLICT (tenant_id) DO NOTHING", (s.tenant, "field-" + self.request["runId"]))
                conn.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) "
                             "VALUES(%s,%s,'field-owner','field owner')", (s.tenant, owner))
            self.cohort.ready = True
        self.observer.poll_resources(self.node)
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(s.dsn))
        with Session(engine, info={"integrated": True}) as session, session.begin():
            session.connection().exec_driver_sql("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
            row = register_contribution(session, tenant_id=UUID(s.tenant), registered_by_user_id=owner,
                                        payload=ContributionInput(s.identity, "/contribution"),
                                        now=datetime.now(timezone.utc))
            assert row.status == "pending"
            self.cid = row.contribution_id
        engine.dispose()
        folder = SOURCE / self.cid
        folder.mkdir(mode=0o755)
        folder.chmod(0o755)
        (folder / "data.bin").write_bytes(b"[2,1]")
        (folder / "data.bin").chmod(0o444)
        case, site = configure_site(s, self.slot, self.old, self.new, self.cid, self.cohort, self.state,
                                    self.request["epoch"], connection)
        assert (case, site) == (self.case, self.site)

    def activate(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from saintvision.services.storage import activate_contribution
        self.observer.poll_resources(self.node)  # the site's worker keeps this fresh
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(self.s.dsn))
        with Session(engine, info={"integrated": True}) as session, session.begin():
            session.connection().exec_driver_sql("SELECT set_config('inv.tenant_id',%s,true)", (self.s.tenant,))
            assert activate_contribution(session, tenant_id=UUID(self.s.tenant), contribution_id=self.cid,
                                         owner_user_id=self.cohort.owner).status == "active"
        engine.dispose()

    def sign(self, name, negative=False):
        """The three signers work on their own copy and hand back one result each."""
        from node_created_start import record
        document = self.case / name
        digest, prefix = sha(document), "stage-" if name == "stage.json" else ""
        for role, (person, key, password) in enumerate(self.cohort.signers):
            own = key.parent / f"{self.slot}-{prefix or 'plan-'}work"
            own.mkdir(mode=0o700)
            record(own / name, document.read_bytes())
            result = prefix + ("issuer.json" if role == 0 else f"vote{role}.json")
            values = {"독립 도구 체크아웃": os.environ["FIELD_TOOLS"], "받은 제안서 원문 파일": own / name,
                      "독립 대조한 제안서 SHA256": digest, "본인 UUID": person,
                      "issue 또는 approve": "issue" if role == 0 else "approve", "본인 서명 키 파일": key,
                      "본인 키 암호 파일": password, "새 서명 결과 절대 경로": own / result,
                      "비밀이 없는 승인 사유": REASON}
            with self.start() as t:
                if negative and role == 1:
                    other = dict(values, **{"독립 대조한 제안서 SHA256": "0" * 64})
                    expect("NB-64 another hash", t.paste(block("NB-64", other), target="0" * 64), 1, asked=0)
                    other = dict(values, **{"본인 서명 키 파일": self.cohort.signers[2][1]})
                    expect("NB-64 key and password of two people", t.paste(block("NB-64", other), target=digest),
                           2, "authorization refused")
                    assert not (own / result).exists()
                expect(f"{self.slot} NB-64 {result}", t.paste(block("NB-64", values), target=digest), 0,
                       "SIGNATURE_SAVED", asked=1)
            record(self.case / result, (own / result).read_bytes())

    # -- the blocks in their written order ------------------------------------------------------
    def action(self, action, label, code, *words, **more):
        values = {"authorize 또는 prepare 또는 status 또는 resume": action, "대기 중인 제공 폴더 번호": self.cid,
                  "다섯 대 초기 전환 최종 마감 파일": self.retire, "실측 제안서 SHA256": self.sha}
        return self.on("control", "NB-63", f"{action} {label}", code, *words, values=values, **more)

    def check_sample(self, label, code, *words, size=5, **more):
        from saintvision.ids import new_id
        values = {"제안서 SHA256": self.sha, "프로젝트 번호": new_id("project"), "진행 중인 실행 번호": new_id("run"),
                  "제공 파일 상대 경로": "data.bin", "파일 바이트 수": size,
                  "원본 SHA256": hashlib.sha256(b"[2,1]").hexdigest(),
                  "제어 서버 CA 파일": self.state / "ca.pem", "제어 서버 인증서 파일": self.state / "control-cert.pem",
                  "제어 서버 통신 키 파일": self.state / "control-key.pem"}
        return self.on("control", "NB-66", label, code, *words, values=values, **more)

    def cancel(self, label, code, *words, proposal="no-proposal", **more):
        return self.on("control", "NB-68", label, code, *words, values={
            "제공 폴더 번호": self.cid, "제안서 SHA256 또는 no-proposal": proposal}, **more)

    def rollback(self, label, code, *words, **more):
        return self.on("control", "NB-69a", label, code, *words, values={
            "설치에 사용한 제안서 SHA256": self.sha}, **more)

    def install(self, label, code, *words, **more):
        return self.on("control", "NB-65", label, code, *words, values={
            "준비 때 대조한 제안서 SHA256": self.sha}, **more)

    def reapprove(self, side, label="", code=0, *words, **more):
        return self.on("node", "NB-69b", f"{side} {label}", code, *(words or ("REAPPROVAL_REQUIRED",)),
                       values={"기존이면 old 교체 뒤면 new": side}, **more)

    def before_registration(self, guards):
        if guards:
            self.on("node", "NB-61", "another host name", 1, asked=0,
                    changes={"현재 역할 PC의 hostname 출력": "other-host"})
            self.on("node", "NB-61", "another package list", 2, asked=0,
                    changes={"승인 패키지 목록 SHA256": "0" * 64})
            self.on("node", "NB-61", "wrong number", 2, "실행하지 않았습니다", asked=1,
                    answer=lambda n: f"{self.s.identity} {(int(n) + 1) % 10000:04d}")
        out = self.on("node", "NB-61", "", 0, "enabled", "active", "Avail", "DISK_REVIEWED", asked=1)
        assert out.index("enabled") < out.index("DISK_REVIEWED")

    def to_stage(self, guards):
        if guards:
            self.reapprove("old", "before any pause", 2, "절대 경로의 파일이 아닙니다", asked=0)
            self.on("node", "NB-62", "another node in the answer", 2, "실행하지 않았습니다", asked=1, target="node")
            assert systemd("is-active") == "active" and not (self.old / "boot-paused").exists()
        self.on("node", "NB-62", "", 0, "inactive-disabled", asked=1)
        assert systemd("is-active") == "inactive" and systemd("is-enabled") == "disabled"
        assert (self.old / "boot-paused").read_bytes() == b"maintenance"
        if guards:
            self.action("authorize", "blank DSN", 2, "DSN이 비었습니다", dsn="", asked=2)
            cid, self.cid = self.cid, "stc_" + "0" * 26
            self.action("authorize", "another folder number", 2, asked=0)
            self.cid = cid
            assert not (self.case / "stage.json").exists()
        out = self.action("authorize", "", 0, "authorization-required", asked=2)
        assert last_json(out) == {"stage": "authorization-required", "sha256": sha(self.case / "stage.json")}
        if guards:
            self.action("prepare", "without signatures", 2, "unconfirmed")
        self.sign("stage.json", negative=guards)

    def to_proposal(self):
        out = self.action("prepare", "", 0, '"prepared"', asked=2)
        self.sha = last_json(out)["sha256"]
        assert self.sha == sha(self.case / "proposal.json")
        assert not self.running(self.container)
        self.plan = json.loads((self.case / "proposal.json").read_bytes())

    def running(self, container):
        from fixed_renewal_interruptions import inspect
        return inspect(container)["State"]["Running"]

    def serving(self, name, root):
        """The fixture follows the container that now serves this node."""
        from fixed_renewal_interruptions import inspect, stable
        self.s.root, self.s.name = root, name
        self.s.original = stable(inspect(name))

    def supervise(self, side, prefix, previous):
        from five_fleet_storage import admit
        self.reapprove(side, asked=1)
        admit(self.s, previous, self.fingerprint, self.observer, self.db, self.node, restored=True, prefix=prefix)
        assert systemd("is-active") == "active" and systemd("is-enabled") == "enabled"

    def back_to_old(self):
        from five_fleet_storage import unit_bytes
        from node_host_boot import UNIT_PATH
        assert self.running(self.container) and UNIT_PATH.read_bytes() == unit_bytes(self.s, self.old)
        self.supervise("old", "again-", self.previous)
        self.release("returned.service")

    def release(self, archive):
        from five_fleet_storage import boot_action, release_unit
        boot_action(self.s, "pause", "--supervision-only")
        release_unit(self.s, archive)


def occupied(endpoint):
    address = urlsplit(endpoint)
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((address.hostname, address.port))
    server.listen()
    return server


def start_node(request, cycle, slot, cohort, connection, guards=False):
    n = Node(request, cycle, slot, cohort)
    n.prepare()
    n.before_registration(guards)
    n.register(connection)
    n.to_stage(guards)
    return n


def remote_account(s, slot):
    from contribution_split_transport import split_transport
    return split_transport(Path(sys.executable), s.worker.with_name("node_contribution_receiver.py"),
                           s.identity, s.home / ("ssh-" + slot))


def check_key_line(request, slot):
    home = Path(request["workspace"]) / "operator"
    line = (home / ("ssh-" + slot) / "authorized").read_text().strip()
    options, key = line.rsplit(" ssh-ed25519 ", 1)
    text = block("authorized-key", bare={"<영구Python>": sys.executable, "<패키지>": home / "normal"})
    assert text.strip() == options + " ssh-ed25519 <전용공개키>" and key
    note("ok   the SSH account uses the written key line")


def sampled(n):
    """Blocks of a finished start: two pending samples around the new supervisor, then active."""
    n.serving(n.plan["host"]["container"], n.new)
    n.observer.poll_resources(n.node)
    n.check_sample("pending", 0, "sample-confirmed-pending", asked=2)


def activate_node(request, cycle, slot, cohort, connection, guards):
    from fixed_renewal_interruptions import inspect, stable
    from five_fleet_storage import check_read_only
    from node_contribution_enrollment import SOURCE
    from node_fixed_runtime import docker_action
    from node_host_container import stopped
    n = start_node(request, cycle, slot, cohort, connection, guards)
    if slot == "node4":
        check_key_line(request, slot)
    n.to_proposal()
    if guards:
        n.install("without votes", 2, "절대 경로의 파일이 아닙니다", asked=0)
        n.cancel("no-proposal while one exists", 1, asked=0)
    n.sign("proposal.json")
    if guards:
        n.rollback("before the decision", 2, "unconfirmed", asked=2)
    n.install("", 0, "awaiting-sample", asked=2)
    new = n.plan["host"]["container"]
    assert n.running(new) and not n.running(n.container)
    if guards:
        n.install("a second time", 2, "unconfirmed")
        n.cancel("after the decision", 2, "unconfirmed", proposal=n.sha)
        n.check_sample("another size", 1, asked=0, size=6)
    if slot == "node4":
        before = stable(inspect(new))
        docker_action("stop", new)
        stopped(new)
        assert last_json(n.action("status", "after power loss", 0))["stage"] == "restart-required"
        assert last_json(n.action("resume", "after power loss", 0))["stage"] == "awaiting-sample"
        assert stable(inspect(new)) == before and not n.running(n.container)
    sampled(n)
    n.supervise("new", "pending-", n.container)
    n.check_sample("pending under the supervisor", 0, "sample-confirmed-pending")
    n.activate()
    n.check_sample("active", 0, '"active"')
    n.s.verify_preserved()
    check_read_only(n.s, SOURCE / n.cid)
    n.release("replacement.service")
    return n


def first_expectation(n):
    """NB-57b after the folder is active. The catalogue row and the Run are the owner's own steps."""
    from saintvision.ids import new_id
    s = n.s
    project, run, location = new_id("project"), new_id("run"), new_id("data_location")
    with psycopg.connect(s.dsn) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (s.tenant,))
        conn.execute("INSERT INTO public.projects(tenant_id,project_id,code,display_name) "
                     "VALUES(%s,%s,'field','Field')", (s.tenant, project))
        conn.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                     (s.tenant, project))
        conn.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)", (s.tenant, project, run))
        conn.execute("INSERT INTO public.data_locations(location_id,tenant_id,contribution_id,project_id,uri,kind,"
                     "relative_path,byte_size) VALUES(%s,%s,%s,%s,%s,'dataset','data.bin',5)",
                     (location, s.tenant, n.cid, project, "file:field/" + location))
    digest = hashlib.sha256(b"[2,1]").hexdigest()
    values = {"조직 UUID": s.tenant, "프로젝트 번호 prj_": project, "진행 중인 실행 번호 run_": run,
              "제공 노드 번호 nod_": s.identity, "제공 폴더 번호 stc_": n.cid,
              "제품에 등록된 제공 폴더의 절대 경로": "/contribution",
              "표본 정책의 폴더 판본": n.plan["registration"]["version"], "파일 위치 번호 dtl_": location,
              "위치 판본. 새 위치는 1": 1, "폴더 안의 상대 경로": "data.bin", "NB-57a의 BYTES": 5,
              "NB-57a의 SHA256": digest, "사유. 개인 정보와 비밀 값은 적지 않음": REASON,
              "제어 서버 CA 파일": n.state / "ca.pem", "제어 서버 인증서 파일": n.state / "control-cert.pem",
              "제어 서버 비공개키 파일": n.state / "control-key.pem"}

    def row():
        with psycopg.connect(s.dsn) as conn:
            return conn.execute("SELECT ready,checksum_sha256 FROM public.data_locations WHERE location_id=%s",
                                (location,)).fetchone()

    def paste(label, code, *words, asked=2, **changed):
        n.observer.poll_resources(n.node)
        with n.start() as t:
            return expect("NB-57b " + label, t.paste(block("NB-57b", values | changed), target=s.identity,
                                                      dsn=s.dsn), code, *words, asked=asked)
    paste("host folder instead of the registered one", 2, "FOLDER_CHANGED",
          **{"제품에 등록된 제공 폴더의 절대 경로": "/srv/saintvision-contributions/" + n.cid})
    paste("another content", 2, "SAMPLE_MISMATCH", "아직 확인되지 않았습니다", **{"NB-57a의 SHA256": "1" * 64})
    paste("above one MiB", 2, "1 MiB", asked=0, **{"NB-57a의 BYTES": 1048577})
    assert row() == (False, None)
    paste("", 0, f"BASELINE_OK {location} 5 {digest}")
    assert row() == (True, digest)
    paste("again", 2, "BASELINE_ALREADY_SET", "이미 확인된 위치입니다")
    assert row() == (True, digest)


def network(port, allow):
    subprocess.run(["iptables", "-D" if allow else "-I", "INPUT", "-p", "tcp", "--dport", str(port), "-j", "REJECT",
                    "--reject-with", "tcp-reset"], check=True, capture_output=True)


def unreachable_node(request, cycle, cohort, connection):
    """Preparation is claimed, but the node never hears of it."""
    n = start_node(request, cycle, "node4", cohort, connection)
    network(connection["port"], allow=False)
    try:
        n.action("prepare", "node unreachable", 2, "unconfirmed")
        n.cancel("node unreachable", 2, "unconfirmed")
    finally:
        network(connection["port"], allow=True)
    assert n.running(n.container)
    assert last_json(n.action("status", "never prepared", 0)) == {"stage": "not-prepared"}
    n.cancel("wrong number", 2, "실행하지 않았습니다", answer=lambda _: n.s.identity + " 0000")
    n.cancel("", 0, '"cancelled"', asked=2)
    n.back_to_old()


def prepared_node(request, cycle, cohort):
    n = start_node(request, cycle, "node1", cohort, "local")
    n.to_proposal()
    n.cancel("another proposal", 2, "unconfirmed", proposal="0" * 64)
    assert not n.running(n.container)
    n.cancel("", 0, '"cancelled"', proposal=n.sha, asked=2)
    assert last_json(n.action("status", "after cancellation", 0))["stage"] == "cancelled"
    n.back_to_old()


def failed_start(request, cycle, slot, cohort, resume):
    """The new container cannot bind its published address; nothing of the old node is lost."""
    n = start_node(request, cycle, slot, cohort, "local")
    n.to_proposal()
    n.sign("proposal.json")
    with occupied(n.plan["channel"]["endpoint"]):
        n.install("port in use", 2, "unconfirmed")
    assert not n.running(n.container) and not n.running(n.plan["host"]["container"])
    assert last_json(n.action("status", "after the failed start", 0))["stage"] == "incomplete"
    if resume:
        assert last_json(n.action("resume", "after the port is free", 0))["stage"] == "awaiting-sample"
        sampled(n)
        n.rollback("after a confirmed start", 2, "unconfirmed")
        assert n.running(n.plan["host"]["container"])
        return
    n.rollback("", 0, '"rolled-back"', asked=2)
    assert last_json(n.action("status", "after rollback", 0))["stage"] == "rolled-back"
    n.back_to_old()


def people(home):
    """Three offline signers with encrypted keys in separate folders."""
    from cryptography.hazmat.primitives import serialization as form
    from fixed_overlap_publication import voters
    from node_transition_approval import TRUST
    requester, keys = voters()
    keys.pop(requester)
    result = []
    issuer = (home / "offline/approval.key").read_bytes(), (home / "offline/approval.password").read_bytes()
    rows = [((TRUST / "operator.person-id").read_text().strip(), *issuer)]
    for person, key in keys.items():
        password = secrets.token_hex(16).encode()
        rows.append((person, key.private_bytes(form.Encoding.PEM, form.PrivateFormat.PKCS8,
                                               form.BestAvailableEncryption(password)), password))
    for index, (person, key, password) in enumerate(rows):
        folder = home / "signers" / str(index)
        folder.mkdir(mode=0o700, parents=True)
        for name, data in (("key.pem", key), ("password", password)):
            with os.fdopen(os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                out.write(data)
        result.append((person, folder / "key.pem", folder / "password"))
    return result


def stage(case):
    from five_fleet_regular_cycle import RegularCycle, publish_json
    from fixed_renewal_interruptions import Scenario
    from node_contribution_enrollment import SOURCE
    from saintvision.ids import new_id
    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    assert request["command"] == "five-rerenew" and os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0
    home = Path(request["workspace"]) / "operator"
    tools = home / "normal"
    cycle = RegularCycle(pilot=tools / "tools/lan_pilot.py", worker=tools / "deploy/lan/worker_leaf_rotation.py",
                         state=home / "state", output=home / "rounds/five-rerenew",
                         worker_roots={n["nodeId"]: home / "workers" / slot for slot, n in request["nodes"].items()},
                         bundle=home / "batches/five-rerenew")
    SOURCE.mkdir(mode=0o755)
    SOURCE.chmod(0o755)
    cohort = SimpleNamespace(owner=new_id("user"), ready=False, worker_config=None, signers=people(home))

    def over_ssh(slot):
        return remote_account(Scenario(request, slot, cycle.bundle, cycle.output), slot)
    if case == "activate":
        with nullcontext("local") as link:
            first = activate_node(request, cycle, "node2", cohort, link, guards=True)
        with over_ssh("node4") as link:
            activate_node(request, cycle, "node4", cohort, link, guards=False)
        first_expectation(first)
    else:
        with over_ssh("node4") as link:
            unreachable_node(request, cycle, cohort, link)
        prepared_node(request, cycle, cohort)
        failed_start(request, cycle, "node2", cohort, resume=False)
        failed_start(request, cycle, "node5", cohort, resume=True)
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case": "storage-write-after", "result": "PASS"})
    note(case, "PASS")


def main():
    """Use the existing fleet run; only its last command is replaced by this file."""
    import fixed_renewal_runner as runner
    case = os.environ["FIELD_CASE"]
    assert case in ("activate", "undo")
    original = runner.Harness.run_external

    def run_external(self, key, *args, **kwargs):
        if key == "five-rerenew":
            self.commands[key] = [sys.executable, str(Path(__file__).resolve()), "_stage", case]
        return original(self, key, *args, **kwargs)
    with patch.object(runner.Harness, "run_external", run_external):
        runner.main()


if __name__ == "__main__":
    with where():
        stage(sys.argv[2]) if sys.argv[1:2] == ["_stage"] else main()
