"""Judge the four AC-12 items that only the operating site can measure.

``tools/collect_s12_acceptance_evidence.py --on-site-evidence FOLDER`` calls ``judge``. The folder
holds one ``<item id>.json`` per measured item and the raw files it names. A verdict written in
those files is never used: the answer comes from their times, counts, digests and per-Node
results, and from the operating database itself. docs/on-site-evidence.md lists the fields.

* no file for an item: BLOCKED_EXTERNAL, as before;
* a file that is unreadable, or that does not fit this commit, these images, this database or
  this time: FAIL;
* a disposable environment, synthetic data or a CI runner: FAIL.

What reaches the report is limited to counts, seconds, times, digests and the fixed sentences in
this file. Identifiers, addresses, database names and accounts stay in the raw files, which are
never committed.

Two read-only commands produce raw files::

    python tools/on_site_evidence.py snapshot --dsn-env NAME --out before.json
    python tools/on_site_evidence.py objects --folder COPY --out objects-source.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable
from urllib.parse import urlsplit

TOOLS = Path(__file__).resolve().parent
for _entry in (TOOLS, TOOLS.parent / "src", TOOLS.parent / "services/control-plane/src"):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

SCHEMA = "saintvision-on-site-evidence:1"
SNAPSHOT = "saintvision-database-snapshot:1"
OBJECTS = "saintvision-object-inventory:1"
BROWSER, JOURNEY, OPERATIONAL, RECOVERY = ITEMS = (
    "authenticated-browser-acceptance-on-physical-node", "five-node-full-journey",
    "operational-rpo-rto-measured", "real-pitr-target-time-recovery")
#: The same objectives the product records with every drill (operations_pilot.TARGET_*_SECONDS).
TARGET_RPO_SECONDS, TARGET_RTO_SECONDS = 15 * 60, 60 * 60
MAX_AGE = dt.timedelta(days=14)
MAX_DURATION = dt.timedelta(days=3)
MAX_BYTES = 64 * 1024 * 1024
MAX_OBSERVATION_AGE = 60  # seconds, the browser tool's own default
HEADER = {"schemaVersion", "item", "codeSha", "images", "environment", "syntheticData",
          "systemIdSha256", "startedAt", "finishedAt", "facts"}
CONFIRMED = ["login", "five-nodes", "logout"]
SERVICE = {"page": 200, "ready": 200, "session-without-token": 401, "session-with-token": 200}
HEX64 = re.compile(r"[0-9a-f]{64}")
DISPOSABLE = re.compile(r"(?i)^(inv_(backend_test|rls|s03|test|drill)_|invdev$|card\d+_)|(^|_)(test|tmp|ci|fixture)(_|$)")
LIMITS = [
    "파일의 출처는 증명하지 못합니다. 원자료의 숫자가 서로 맞고 운영 DB의 기록과 맞는지만 확인합니다.",
    "운영 환경이고 합성 자료가 아니라는 말은 작성자의 신고입니다. DB 식별값, 이미지, 기록과의 대조로 보완합니다.",
    "노드 다섯 대가 서로 다른 실제 PC인지는 확인하지 못합니다. 등록된 노드가 서로 다른 것만 확인합니다.",
    "장비 밖 백업의 위치는 DB에 기록된 선언입니다. 실제 장소는 사람이 확인해야 합니다.",
    "복원한 서비스의 답이 정말 복원한 쪽에서 나왔는지는 작성자의 기록입니다. 복원이 끝난 뒤의 시각인지만 확인합니다.",
    "화면 도구가 시험용 옵션으로 실행됐는지는 그 도구의 기록만으로 모두 가려내지 못합니다.",
]


class Refused(Exception):
    """A fixed sentence. Never text or a value from a raw file."""


def need(condition: Any, reason: str) -> None:
    if not condition:
        raise Refused(reason)


def sha256(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def moment(value: Any) -> dt.datetime:
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError, TypeError):
        raise Refused("시각을 읽을 수 없음") from None
    need(result.tzinfo is not None, "시각에 시간대가 없음")
    return result.astimezone(dt.timezone.utc)


def whole(value: Any) -> bool:
    return type(value) is int and value >= 0


def read(path: Path) -> tuple[dict, str]:
    """A plain JSON object and the digest of its bytes. Repeated keys are refused."""
    def once(pairs):
        value = dict(pairs)
        need(len(value) == len(pairs), "같은 이름이 두 번 나오는 파일")
        return value
    try:
        need(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES, "파일이 없거나 받을 수 없는 형식")
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=once)
    except (OSError, ValueError, RecursionError):
        raise Refused("파일을 읽을 수 없음") from None
    need(isinstance(value, dict), "파일이 JSON 객체가 아님")
    return value, sha256(raw)


# ------------------------------------------------------------------ the approved images

def approved_images(path: Path | None, code_sha: str, database: dict) -> dict[str, str]:
    """The images of ``role_release_manifest.py``'s manifest, which must be for this commit and database."""
    need(path is not None, "승인한 이미지 목록(--release-manifest)을 주지 않음")
    from role_release_manifest import CANDIDATE, _manifest
    try:
        manifest = _manifest(path)
    except (ValueError, OSError, TypeError, KeyError, AttributeError):
        raise Refused("승인한 이미지 목록을 읽을 수 없음") from None
    need(set(manifest["services"]) == CANDIDATE, "후보 다섯 서비스가 필요함")
    need(manifest["sourceSha"] == code_sha, "승인한 이미지 목록의 커밋이 다름")
    need(manifest["alembicVersion"] == database["revision"] and manifest["controlEpoch"] == database["epoch"],
         "승인한 이미지 목록과 운영 DB의 버전 또는 세대가 다름")
    return {name: service["imageId"] for name, service in manifest["services"].items()}


# ------------------------------------------------------------------ the operating database

#: The timeline comes from the current WAL file: after a promotion the control file still names the old one for a while.
IDENTITY = """SELECT (SELECT system_identifier::text FROM pg_control_system()),
    CASE WHEN pg_is_in_recovery() THEN 0 ELSE ('x'||left(pg_walfile_name(pg_current_wal_lsn()),8))::bit(32)::int END,
    pg_is_in_recovery(), current_database()"""
INSTANCE = "SELECT pg_postmaster_start_time(), current_setting('data_directory'), current_setting('port')"


class Site:
    """Read-only questions to the operating database, inside one tenant."""

    def __init__(self, dsn: str, tenant: str):
        self.dsn, self.tenant = dsn, tenant

    def read(self, question: Callable[[Any], Any]) -> Any:
        import psycopg
        try:
            with psycopg.connect(self.dsn, connect_timeout=5) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout='30s'")
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (self.tenant,))
                return question(conn)
        except psycopg.Error:
            raise Refused("운영 DB의 기록을 읽을 수 없음") from None

    def rows(self, query: str, values: tuple = ()) -> list[tuple]:
        return self.read(lambda conn: conn.execute(query, values).fetchall())

    def identity(self) -> dict:
        system, timeline, recovering, name = self.rows(IDENTITY)[0]
        revisions = [row[0] for row in self.rows("SELECT version_num FROM public.alembic_version")]
        epochs = self.rows("SELECT epoch FROM inv.control_epoch WHERE singleton")
        need(len(revisions) == 1 and len(epochs) == 1, "운영 DB의 버전 또는 세대를 하나로 정할 수 없음")
        return {"system": sha256(system), "timeline": timeline, "recovering": recovering,
                "disposable": bool(DISPOSABLE.search(name)), "revision": revisions[0], "epoch": str(epochs[0][0])}

    def tables(self) -> set[str]:
        """Every table a snapshot of this database has to list; the same question ``recovery_drill._table_counts`` asks."""
        return {f"{schema}.{table}" for schema, table in self.rows(
            "SELECT schemaname, tablename FROM pg_catalog.pg_tables WHERE schemaname IN ('public', 'inv')")}

    def nodes(self) -> set[str]:
        """The Nodes connected right now, as the kernel decides it for a linked Node.

        ``catalogued`` alone accepts a Node enrolled before links existed on its stored status, so the same state
        (current certificate, channel and epoch, a heartbeat within 15 seconds, not isolated) is asked of every Node."""
        from inv.business_auth import catalogued
        ready = """SELECT node_id FROM inv.nodes WHERE tenant_id=%s
            AND public.business_node_state(tenant_id,node_id,NULL,false)->>'reason'='ready'"""
        return self.read(lambda conn: {node for (node,) in conn.execute(ready, (self.tenant,)).fetchall()
                                       if catalogued(conn, self.tenant, node, lock=False)})

    def active_user(self, user: str) -> bool:
        return bool(self.rows("SELECT 1 FROM public.users WHERE tenant_id=%s AND user_id=%s AND status='active'", (self.tenant, user)))

    def run(self, run: str) -> dict | None:
        found = self.rows("""SELECT r.state,r.created_at,
              (SELECT max(c.completed_at) FROM inv.result_completions c WHERE c.tenant_id=r.tenant_id AND c.run_id=r.run_id),
              ARRAY(SELECT DISTINCT s.node_id FROM inv.resource_leases l JOIN inv.resources s USING(tenant_id,resource_id)
                    WHERE l.tenant_id=r.tenant_id AND l.run_id=r.run_id),
              EXISTS(SELECT 1 FROM inv.workspace_starts w WHERE w.tenant_id=r.tenant_id AND w.run_id=r.run_id), r.updated_at
            FROM inv.runs r WHERE r.tenant_id=%s AND r.run_id=%s""", (self.tenant, run))
        return dict(zip(("state", "created", "completed", "nodes", "workspace", "updated"), found[0])) if found else None

    def deployment(self, deployment: str) -> dict | None:
        found = self.rows("""SELECT d.status,d.environment,d.deployed_at,u.consumed_at,
              (SELECT count(DISTINCT v.voter) FROM public.deployment_votes v WHERE v.tenant_id=d.tenant_id AND v.approval_id=d.approval_id)
            FROM public.deployments d JOIN inv.deployment_uses u USING(tenant_id,deployment_id)
            WHERE d.tenant_id=%s AND d.deployment_id=%s AND u.approval_id=d.approval_id""", (self.tenant, deployment))
        return dict(zip(("status", "environment", "deployed", "consumed", "votes"), found[0])) if found else None

    def retried(self, failed: str, recovered: str) -> bool:
        return bool(self.rows("""SELECT 1 FROM inv.model_retry_lineage WHERE tenant_id=%s AND parent_run_id=%s AND child_run_id=%s
            UNION ALL SELECT 1 FROM inv.shard_recoveries r
              JOIN inv.shard_commands a ON a.tenant_id=r.tenant_id AND a.project_id=r.project_id AND a.plan_id=r.source_plan_id
              JOIN inv.shard_commands b ON b.tenant_id=r.tenant_id AND b.project_id=r.project_id AND b.plan_id=r.plan_id
                AND b.shard_index=a.shard_index
            WHERE r.tenant_id=%s AND a.run_id=%s AND b.run_id=%s""", (self.tenant, failed, recovered) * 2))

    def backup(self, backup: str) -> dict | None:
        found = self.rows("""SELECT verified,off_site,verified_at,completed_at,retention_until,byte_size,kind
            FROM public.backup_records WHERE tenant_id=%s AND backup_id=%s""", (self.tenant, backup))
        return dict(zip(("verified", "offSite", "verifiedAt", "completedAt", "retention", "bytes", "kind"), found[0])) if found else None


# ------------------------------------------------------------------ one evidence file

class Evidence:
    def __init__(self, folder: Path, item: str, *, code_sha: str, images: dict, database: dict,
                 committed: dt.datetime, now: dt.datetime):
        self.folder, self.used, self.code_sha = folder, {}, code_sha
        document, digest = read(folder / f"{item}.json")
        self.used[f"{item}.json"] = digest
        need(set(document) - {"confirmation"} == HEADER and ("confirmation" in document) is (item == BROWSER),
             "증거 파일의 항목이 정해진 것과 다름")
        need(document["schemaVersion"] == SCHEMA and document["item"] == item, "증거 파일의 종류가 다름")
        need(document["codeSha"] == code_sha, "후보 커밋이 다름")
        need(isinstance(document["images"], dict) and document["images"] == images, "이미지 해시가 승인한 목록과 다름")
        need(document["environment"] == "production", "운영 환경의 증거가 아님")
        need(document["syntheticData"] is False, "합성 자료의 증거는 쓸 수 없음")
        need(document["systemIdSha256"] == database["system"], "운영 DB가 아닌 다른 DB의 증거")
        need(isinstance(document["facts"], dict), "원자료 목록이 없음")
        self.facts, self.confirmation = document["facts"], document.get("confirmation")
        self.started, self.finished, self.now = moment(document["startedAt"]), moment(document["finishedAt"]), now
        need(committed <= self.started, "후보 커밋보다 먼저 잰 증거")
        need(self.started < self.finished <= now, "측정 시작과 끝의 시각이 맞지 않음")
        need(now - self.finished <= MAX_AGE, "측정한 지 14일이 지남")
        need(self.finished - self.started <= MAX_DURATION, "측정 기간이 3일을 넘음")

    def exactly(self, *names: str) -> None:
        need(set(self.facts) == set(names), "원자료의 항목이 정해진 것과 다름")

    def inside(self, value: Any) -> dt.datetime:
        when = value.astimezone(dt.timezone.utc) if isinstance(value, dt.datetime) else moment(value)
        need(self.started <= when <= self.finished, "측정 기간 밖의 시각이 있음")
        return when

    def attached(self, name: str) -> dict:
        row = self.facts[name]
        need(isinstance(row, dict) and set(row) == {"file", "sha256"} and isinstance(row["file"], str)
             and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", row["file"]), "원자료 파일의 표시가 잘못됨")
        value, digest = read(self.folder / row["file"])
        need(digest == row["sha256"], "원자료 파일의 해시가 다름")
        self.used[name] = digest
        return value


# ------------------------------------------------------------------ the four judgements

def _origin(value: Any) -> str:
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except (ValueError, AttributeError, TypeError):
        raise Refused("화면 주소를 읽을 수 없음") from None
    need(parts.scheme == "https" and host and host != "localhost" and not host.startswith("127.") and host != "::1",
         "운영 화면의 주소가 아님")
    return parts.netloc.lower()


def browser(evidence: Evidence, site: Site, database: dict) -> dict:
    import verify_five_node_browser_acceptance as five
    import verify_portal_login_acceptance as portal
    evidence.exactly("login", "nodes")
    login, nodes = evidence.attached("login"), evidence.attached("nodes")

    need(portal.only_allowlisted_result(login) and set(login) == portal.TOP_LEVEL_KEYS, "로그인 기록의 형식이 다름")
    need(isinstance(login["steps"], dict) and login["error"] is None and all(portal.verdict(login).values()),
         "로그인 기록에 통과하지 못한 단계가 있음")
    boundary = login["boundary"] or {}
    need(boundary.get("credentialExported") is False and boundary.get("argvHasNoCredential") is True
         and boundary.get("environmentHasNoCredential") is True, "로그인 기록의 비밀값 보호 조건이 맞지 않음")
    need(evidence.inside(login["startedAtUtc"]) < evidence.inside(login["finishedAtUtc"]), "로그인 기록의 시각이 맞지 않음")

    need(nodes.get("schemaVersion") == "five-node-browser-acceptance:2" and nodes.get("fixtureOnly") is False,
         "실제 화면에서 만든 노드 기록이 아님")
    made = nodes.get("provenance") or {}
    need(made.get("sourceRevision") == evidence.code_sha, "노드 기록을 만든 커밋이 다름")
    need(made.get("toolSha256") == sha256(Path(five.__file__).read_bytes()), "노드 기록을 만든 도구가 다름")
    need(_origin(login["portal"]) == _origin(nodes.get("targetPortalUrl")), "로그인 화면과 노드 화면의 주소가 다름")
    seen_at = evidence.inside(nodes.get("timestamp"))
    expected, details = nodes.get("expectedNodes"), nodes.get("details")
    need(isinstance(expected, list) and all(isinstance(node, str) for node in expected) and len(set(expected)) == len(expected) == 5,
         "서로 다른 노드 다섯 대의 기록이 아님")
    need(set(expected) <= site.nodes(), "지금 연결되어 있지 않은 노드가 있음")
    results = details.get("nodeResources") if isinstance(details, dict) else None
    need(isinstance(results, dict) and set(results) == set(expected), "노드별 결과가 다섯 개가 아님")
    for row in results.values():
        need(isinstance(row, dict), "노드별 결과를 읽을 수 없음")
        for key in ("heartbeatWireLatest", "resourceObservedAtLatest"):
            age = (seen_at - moment(row.get(key))).total_seconds()
            need(-5 <= age <= MAX_OBSERVATION_AGE, "노드의 관측이 오래됐거나 미래의 시각임")
        moved = [row.get(key) for key in ("distinctHeartbeatTimestamps", "distinctResourceSnapshots")]
        need(whole(row.get("wirePollCount")) and row["wirePollCount"] >= 2 and all(map(whole, moved)) and max(moved) >= 2,
             "노드의 관측이 새로 바뀌는 것을 보지 못함")
        need(row.get("resourceErrorOrUnmeasured") is False, "자원을 읽지 못한 노드가 있음")
    need(details.get("stableDOM") is True and details.get("staleWarning") is None and details.get("pageErrors") == []
         and (details.get("gatewayStatus") or {}).get("healthy") is True, "노드 화면에 오류나 경고가 있음")

    # A person's word is kept apart from what was measured, and cannot replace it.
    person = evidence.confirmation
    need(isinstance(person, dict) and set(person) == {"userId", "confirmedAt", "checked"} and person["checked"] == CONFIRMED,
         "사람의 확인 기록이 없거나 확인한 내용이 다름")
    confirmed = moment(person["confirmedAt"])
    need(seen_at <= confirmed <= evidence.now, "사람이 확인한 시각이 측정보다 앞서거나 미래임")
    need(isinstance(person["userId"], str) and site.active_user(person["userId"]), "확인한 사람이 운영 DB의 사용자가 아님")
    return {"automatic": {"loginChecks": len(portal.CHECK_KEYS), "nodes": len(results), "observedAt": seen_at.isoformat()},
            "human": {"confirmedBySha256": sha256(person["userId"]), "confirmedAt": confirmed.isoformat()}}


def journey(evidence: Evidence, site: Site, database: dict) -> dict:
    evidence.exactly("runs", "developmentRun", "deployment", "recovery")
    facts, known = evidence.facts, site.nodes()
    runs = facts["runs"]
    need(isinstance(runs, list) and len(runs) == 5 and all(isinstance(row, dict) and set(row) == {"node", "run"}
         and all(isinstance(value, str) for value in row.values()) for row in runs), "노드별 실행이 다섯 개가 아님")
    need(len({row["node"] for row in runs}) == len({row["run"] for row in runs}) == 5, "노드나 실행이 겹침")
    need({row["node"] for row in runs} <= known, "지금 연결되어 있지 않은 노드가 있음")

    def finished(run: Any, node: str | None = None) -> dict:
        found = site.run(run) if isinstance(run, str) else None
        need(found is not None, "운영 DB에 없는 실행이 있음")
        need(found["state"] == "succeeded" and found["completed"] is not None, "성공으로 끝나지 않은 실행이 있음")
        need(evidence.inside(found["created"]) <= evidence.inside(found["completed"]), "실행의 시각이 맞지 않음")
        need(node is None or found["nodes"] == [node], "실행이 적힌 노드에서 돌지 않음")
        return found
    for row in runs:
        finished(row["run"], row["node"])
    need(finished(facts["developmentRun"])["workspace"] is True, "작업공간에서 시작한 개발 실행이 아님")

    deployed = site.deployment(facts["deployment"]) if isinstance(facts["deployment"], str) else None
    need(deployed is not None, "승인을 사용한 배포 기록이 운영 DB에 없음")
    need(deployed["status"] == "active" and deployed["environment"] == "pilot" and deployed["votes"] >= 2,
         "두 사람이 승인해 운영에 올린 배포가 아님")
    evidence.inside(deployed["deployed"])

    pair = facts["recovery"]
    need(isinstance(pair, dict) and set(pair) == {"failedRun", "recoveredRun"} and all(isinstance(v, str) for v in pair.values()),
         "장애 복구 기록의 형식이 다름")
    failed, recovered = site.run(pair["failedRun"]), finished(pair["recoveredRun"])
    need(failed is not None and failed["state"] == "failed", "실패한 실행이 운영 DB에 없음")
    need(site.retried(pair["failedRun"], pair["recoveredRun"]), "실패한 실행을 이어받은 복구가 아님")
    need(evidence.inside(failed["created"]) < evidence.inside(recovered["created"]), "복구가 실패보다 먼저 시작됨")
    return {"automatic": {"nodes": 5, "runs": 5, "developmentRun": True, "deploymentVotes": deployed["votes"],
                          "recoveredOnAnotherNode": not set(failed["nodes"]) & set(recovered["nodes"])}}


SNAPSHOT_KEYS = {"schemaVersion", "takenAt", "systemIdSha256", "instanceSha256", "timeline", "inRecovery", "lastReplayAt",
                 "archiving", "revision", "counts", "content", "privileges", "authorisation"}
GRANTS = {"table": "tableGrantCount", "column": "columnGrantCount"}
AUTHORISATION = {"roles", "memberships", "rowSecurity", "policies"}


def _digest(value: Any) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _whole_database(shot: dict, tables: set[str]) -> None:
    """Every table and every part of the permissions was read; a list with something left out is no comparison."""
    from recovery_drill import DIGESTED
    counts, content, grants, model = (shot[key] for key in ("counts", "content", "privileges", "authorisation"))
    need(isinstance(counts, dict) and all(map(whole, counts.values())), "행 수를 읽지 못한 표가 있음")
    need(set(counts) == tables, "DB 기록의 표 목록이 운영 DB와 다름")
    need(isinstance(content, dict) and all(map(_digest, content.values())), "내용을 읽지 못한 표가 있음")
    need(set(content) == set(DIGESTED), "내용을 비교해야 하는 표가 빠지거나 더 있음")
    need(isinstance(grants, dict) and set(grants) == {*GRANTS, *GRANTS.values()} and all(
        _digest(grants[key]) and re.fullmatch(r"[1-9][0-9]*", str(grants[count])) for key, count in GRANTS.items()),
         "표와 열의 권한 기록이 빠짐")
    need(isinstance(model, dict) and set(model) == {*AUTHORISATION, "counts"} and all(_digest(model[key]) for key in AUTHORISATION),
         "역할과 행 보안의 기록을 읽지 못했거나 빠짐")
    rows = model["counts"]
    need(isinstance(rows, dict) and set(rows) == AUTHORISATION and all(map(whole, rows.values()))
         and all(rows[key] > 0 for key in AUTHORISATION - {"memberships"}), "역할과 행 보안의 건수가 맞지 않음")


def recovery(evidence: Evidence, site: Site, database: dict, *extra: str) -> dict:
    """Compare what the source held at T, what it held at the failure, and what the separate target holds."""
    evidence.exactly("targetTime", "backup", "before", "after", "target", "still", *extra)
    shots, times, tables = {}, {}, site.tables()
    for name in ("before", "after", "target", "still"):
        shot = shots[name] = evidence.attached(name)
        need(set(shot) == SNAPSHOT_KEYS and shot["schemaVersion"] == SNAPSHOT, "DB 기록의 형식이 다름")
        times[name] = evidence.inside(shot["takenAt"])
        need(shot["systemIdSha256"] == database["system"], "운영 DB나 그 백업에서 만든 DB의 기록이 아님")
        need(shot["revision"] == database["revision"], "DB 기록의 버전이 운영 DB와 다름")
        _whole_database(shot, tables)
        need(_digest(shot["instanceSha256"]) and whole(shot["timeline"])
             and shot["inRecovery"] is False, "DB 기록의 서버 상태가 맞지 않음")
    wanted = evidence.inside(evidence.facts["targetTime"])
    need(times["before"] <= wanted < times["after"] < times["target"] < times["still"], "목표 시점과 기록의 순서가 맞지 않음")

    sources = [shots[name] for name in ("before", "after", "still")]
    need(len({shot["instanceSha256"] for shot in sources}) == 1, "원본 DB의 기록이 같은 서버에서 나온 것이 아님")
    need({shot["timeline"] for shot in sources} == {database["timeline"]}, "운영 DB가 복원으로 바뀌었거나 다른 서버임")
    target = shots["target"]
    need(target["instanceSha256"] != shots["before"]["instanceSha256"] and target["timeline"] > database["timeline"],
         "별도 대상에 복원한 결과가 아님")
    need(all(shot["archiving"] is True for shot in sources), "원본 DB의 연속 보관이 켜져 있지 않음")

    compared = ("counts", "content", "privileges", "authorisation")
    need(any(shots["after"][key] != shots["before"][key] for key in ("counts", "content")),
         "목표 시점 뒤에 바뀐 자료가 없어 시점 복구를 확인할 수 없음")
    need(all(target[key] == shots["before"][key] for key in compared), "복원한 자료나 권한이 목표 시점과 다름")
    replayed = moment(target["lastReplayAt"])
    need(replayed <= wanted, "목표 시점보다 뒤의 변경까지 복원됨")
    rpo = math.ceil((times["after"] - replayed).total_seconds())
    need(rpo <= TARGET_RPO_SECONDS, "잃는 시간이 목표를 넘음")

    copy = site.backup(evidence.facts["backup"]) if isinstance(evidence.facts["backup"], str) else None
    need(copy is not None, "사용한 백업이 운영 DB의 기록에 없음")
    need(copy["verified"] is True and copy["offSite"] is True and copy["kind"] == "base" and copy["bytes"] > 0,
         "장비 밖에 있고 검증된 기준 백업이 아님")
    need(copy["completedAt"] is not None and copy["completedAt"] <= wanted and copy["verifiedAt"] <= evidence.now
         and (copy["retention"] is None or copy["retention"] > evidence.now), "백업의 시각이나 보관 기간이 맞지 않음")
    return {"automatic": {"rpoSeconds": rpo, "targetRpoSeconds": TARGET_RPO_SECONDS, "tables": len(target["counts"]),
                          "rows": sum(target["counts"].values()), "targetTime": wanted.isoformat(),
                          "recoveredTo": replayed.isoformat()}, "failedAt": times["after"], "restoredAt": times["target"]}


def _objects(value: dict) -> dict:
    need(set(value) == {"schemaVersion", "objects"} and value["schemaVersion"] == OBJECTS and isinstance(value["objects"], dict)
         and value["objects"] and all(isinstance(row, dict) and set(row) == {"bytes", "sha256"} and whole(row["bytes"])
             and isinstance(row["sha256"], str) and HEX64.fullmatch(row["sha256"]) for row in value["objects"].values()),
         "파일 저장소 목록의 형식이 다름")
    return value["objects"]


def operational(evidence: Evidence, site: Site, database: dict) -> dict:
    result = recovery(evidence, site, database, "service", "objectsSource", "objectsTarget")
    source, target = _objects(evidence.attached("objectsSource")), _objects(evidence.attached("objectsTarget"))
    need(source == target, "복원한 파일이 원본과 다름")
    checks = evidence.facts["service"]
    need(isinstance(checks, list) and len(checks) == len(SERVICE) and all(
        isinstance(row, dict) and set(row) == {"check", "status", "at"} for row in checks), "복원한 서비스의 확인 기록이 다름")
    need({str(row["check"]): row["status"] for row in checks} == SERVICE, "복원한 서비스가 정해진 답을 하지 않음")
    answered = [evidence.inside(row["at"]) for row in checks]
    # The target's snapshot is taken once it is promoted and complete, so an earlier answer came from something else.
    need(min(answered) > result["restoredAt"], "복원이 끝나기 전에 확인한 서비스 기록")
    rto = math.ceil((max(answered) - result["failedAt"]).total_seconds())
    need(rto <= TARGET_RTO_SECONDS, "복구에 걸린 시간이 목표를 넘음")
    result["automatic"].update(rtoSeconds=rto, targetRtoSeconds=TARGET_RTO_SECONDS, objects=len(target),
                               objectBytes=sum(row["bytes"] for row in target.values()))
    return result


JUDGES = {BROWSER: browser, JOURNEY: journey, OPERATIONAL: operational, RECOVERY: recovery}


def judge(folder: Path | None, *, manifest: Path | None, site: Site | None, code_sha: str | None,
          committed: dt.datetime | None, now: dt.datetime, hosted: bool) -> dict[str, dict]:
    """``{item: {"status", "reason", ...}}`` for every item a file was given for."""
    if folder is None:
        return {}
    given = list(ITEMS)
    if folder.is_dir():
        given = [item for item in ITEMS if os.path.lexists(folder / f"{item}.json")]
    results: dict[str, dict] = {}

    def common():
        need(folder.is_dir(), "증거 폴더를 읽을 수 없음")
        need(not hosted, "CI에서는 운영 증거를 판정하지 않음")
        need(site is not None, "운영 DB에 연결할 값을 주지 않음")
        need(code_sha and committed is not None, "후보 커밋의 시각을 알 수 없음")
        database = site.identity()
        need(database["recovering"] is False and not database["disposable"], "운영 DB가 아니라 일회용이거나 복구 중인 DB임")
        return database, approved_images(manifest, code_sha, database)
    refused, shared = None, None
    try:
        shared = common() if given else None
    except Refused as error:
        refused = str(error)
    for item in given:
        evidence = None
        try:
            need(refused is None, refused or "")
            database, images = shared
            evidence = Evidence(folder, item, code_sha=code_sha, images=images, database=database, committed=committed, now=now)
            found = JUDGES[item](evidence, site, database)
            results[item] = {"status": "PASS", "reason": None, "automatic": found["automatic"], "human": found.get("human"),
                             "measuredFrom": evidence.started.isoformat(), "measuredTo": evidence.finished.isoformat()}
        except Refused as error:
            results[item] = {"status": "FAIL", "reason": str(error)}
        except Exception:  # noqa: BLE001 - its text could carry a value from a raw file
            results[item] = {"status": "FAIL", "reason": "증거를 판정하는 중에 형식 오류가 남"}
        results[item]["rawFiles"] = len(evidence.used) if evidence else 0
        results[item]["rawSha256"] = sha256(json.dumps(evidence.used, sort_keys=True)) if evidence else None
        results[item]["limits"] = LIMITS
    return results


# ------------------------------------------------------------------ a result somebody hands over

FACTS = {BROWSER: {"loginChecks", "nodes", "observedAt"},
         JOURNEY: {"nodes", "runs", "developmentRun", "deploymentVotes", "recoveredOnAnotherNode"},
         RECOVERY: {"rpoSeconds", "targetRpoSeconds", "tables", "rows", "targetTime", "recoveredTo"}}
FACTS[OPERATIONAL] = FACTS[RECOVERY] | {"rtoSeconds", "targetRtoSeconds", "objects", "objectBytes"}
#: What a second judgement of the same raw files must repeat exactly.
REPEATED = ("status", "automatic", "human", "measuredFrom", "measuredTo", "rawFiles", "rawSha256", "limits")


def well_formed(item: str, row: dict) -> bool:
    """Whether a PASS has the parts this judge writes. Only ``confirmed`` says the raw files support it."""
    try:
        facts, person = row["automatic"], row["human"]
        begun, ended = moment(row["measuredFrom"]), moment(row["measuredTo"])
        need(set(facts) == FACTS[item] and row["limits"] == LIMITS and _digest(row["rawSha256"]), "")
        need(whole(row["rawFiles"]) and row["rawFiles"] >= 1 and dt.timedelta() < ended - begun <= MAX_DURATION, "")
        for key, value in facts.items():
            if key in ("observedAt", "targetTime", "recoveredTo"):
                need(moment(value) <= ended and (key == "recoveredTo" or begun <= moment(value)), "")
            elif key in ("developmentRun", "recoveredOnAnotherNode"):
                need(type(value) is bool, "")
            else:
                need(whole(value), "")
        need(facts.get("nodes", 5) == facts.get("runs", 5) == 5 and facts.get("developmentRun", True) is True
             and facts.get("deploymentVotes", 2) >= 2, "")
        need(facts.get("rpoSeconds", 0) <= facts.get("targetRpoSeconds", TARGET_RPO_SECONDS) == TARGET_RPO_SECONDS, "")
        need(facts.get("rtoSeconds", 0) <= facts.get("targetRtoSeconds", TARGET_RTO_SECONDS) == TARGET_RTO_SECONDS, "")
        if item == BROWSER:
            need(set(person) == {"confirmedBySha256", "confirmedAt"} and _digest(person["confirmedBySha256"])
                 and moment(person["confirmedAt"]) >= moment(facts["observedAt"]), "")
        else:
            need(person is None, "")
    except (Refused, KeyError, TypeError, AttributeError):
        return False
    return True


def confirmed(item: str, row: dict, again: dict[str, dict]) -> bool:
    """Whether judging the raw files and the operating database once more gave this same PASS."""
    second = again.get(item)
    return second is not None and second["status"] == "PASS" and all(key in row and row[key] == second.get(key) for key in REPEATED)


# ------------------------------------------------------------------ the two read-only commands

def snapshot(dsn: str) -> dict:
    import psycopg
    import recovery_drill as drill
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        system, timeline, recovering, _name = conn.execute(IDENTITY).fetchone()
        started, folder, port = conn.execute(INSTANCE).fetchone()
        replayed = conn.execute("SELECT pg_last_xact_replay_timestamp()").fetchone()[0]
        revision = conn.execute("SELECT version_num FROM public.alembic_version").fetchone()[0]
    result = {
        "schemaVersion": SNAPSHOT, "systemIdSha256": sha256(system),
        "instanceSha256": sha256(json.dumps([system, started.astimezone(dt.timezone.utc).isoformat(), folder, port])),
        "timeline": timeline, "inRecovery": recovering, "lastReplayAt": replayed.isoformat() if replayed else None,
        "archiving": drill._recovery_capability(dsn)["archivingConfigured"], "revision": revision,
        "counts": drill._table_counts(dsn), "content": drill._content_digest(dsn),
        "privileges": drill._privileges(dsn), "authorisation": drill._authorisation_model(dsn)}
    with psycopg.connect(dsn, connect_timeout=5) as conn:  # after the last read, so a later change is never inside it
        result["takenAt"] = conn.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
    return result


def objects(folder: Path) -> dict:
    rows = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise SystemExit("REFUSED: the folder holds a link")
        if path.is_file():
            with path.open("rb") as stream:
                rows[path.relative_to(folder).as_posix()] = {
                    "bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    return {"schemaVersion": OBJECTS, "objects": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("snapshot", help="what one database holds now")
    one.add_argument("--dsn-env", required=True, help="name of the environment variable with the connection string")
    two = commands.add_parser("objects", help="the files of one copy of the object store")
    two.add_argument("--folder", type=Path, required=True)
    for command in (one, two):
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists():
        print("REFUSED: the output file already exists", file=sys.stderr)
        return 2
    try:
        value = snapshot(os.environ[args.dsn_env]) if args.command == "snapshot" else objects(args.folder)
    except Exception as error:  # noqa: BLE001 - a driver's message can hold the address or the account
        print(f"REFUSED: nothing was written ({type(error).__name__})", file=sys.stderr)
        return 2
    descriptor = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=1, sort_keys=True)
    print(f"wrote {args.command}; keep the file outside the repository")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
