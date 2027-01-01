"""The four answers only the operating site can give: accepted from raw facts, refused in every other case."""
import copy
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from tools import on_site_evidence as tool  # noqa: E402
import verify_five_node_browser_acceptance as five  # noqa: E402
import verify_portal_login_acceptance as portal  # noqa: E402
from recovery_drill import DIGESTED  # noqa: E402

SHA, NOW = "a" * 40, dt.datetime(2027, 1, 5, 12, tzinfo=dt.timezone.utc)
COMMITTED = NOW - dt.timedelta(days=2)
SYSTEM, EPOCH, REVISION = "1" * 64, "00000000-0000-4000-8000-000000000001", "0091_single_operator_approval"
IMAGES = {name: "sha256:" + str(i) * 64 for i, name in enumerate(
    ("control-plane", "worker", "observer", "postgres", "minio"), 1)}
NODES = [f"nod_{index:026d}" for index in range(5)]
RUNS = [f"run_{index:026d}" for index in range(8)]
USER, DEPLOYMENT, BACKUP = "usr_" + "7" * 26, "dep_" + "8" * 26, "bak_" + "9" * 26
HOST = "portal.example"


def at(minutes):
    """A moment of the measurement, which ran from minute 0 to minute 120 and ended an hour ago."""
    return NOW - dt.timedelta(hours=3) + dt.timedelta(minutes=minutes)


class Site:
    def __init__(self):
        self.database = {"system": SYSTEM, "timeline": 1, "recovering": False, "disposable": False, "revision": REVISION, "epoch": EPOCH}
        self.known, self.users = set(NODES), {USER}
        self.runs = {run: {"state": "succeeded", "created": at(10 + index), "completed": at(20 + index), "updated": at(20 + index),
                           "nodes": [NODES[index % 5]], "workspace": index == 5} for index, run in enumerate(RUNS)}
        self.runs[RUNS[6]].update(state="failed", completed=None)
        self.deployed = {"status": "active", "environment": "pilot", "deployed": at(40), "consumed": at(40), "votes": 2}
        self.linked = {(RUNS[6], RUNS[7])}
        self.copy = {"verified": True, "offSite": True, "verifiedAt": at(5), "completedAt": at(4), "retention": None, "bytes": 10, "kind": "base"}

    def identity(self):
        return self.database

    def tables(self):
        return TABLES

    def nodes(self):
        return self.known

    def active_user(self, user):
        return user in self.users

    def run(self, run):
        return self.runs.get(run)

    def deployment(self, deployment):
        return self.deployed if deployment == DEPLOYMENT else None

    def retried(self, failed, recovered):
        return (failed, recovered) in self.linked

    def backup(self, backup):
        return self.copy if backup == BACKUP else None


TABLES = {"public.projects", "inv.runs"}
CONTENT = {name: "5" * 64 for name in DIGESTED}
PRIVILEGES = {"table": "a" * 64, "column": "b" * 64, "tableGrantCount": "9", "columnGrantCount": "9"}
AUTHORISATION = {"roles": "c" * 64, "memberships": "d" * 64, "rowSecurity": "e" * 64, "policies": "f" * 64,
                 "counts": {"roles": 3, "memberships": 0, "rowSecurity": 2, "policies": 2}}


def shot(minute, **changes):
    return {"schemaVersion": tool.SNAPSHOT, "takenAt": at(minute).isoformat(), "systemIdSha256": SYSTEM, "instanceSha256": "4" * 64,
            "timeline": 1, "inRecovery": False, "lastReplayAt": None, "archiving": True, "revision": REVISION,
            "counts": {"public.projects": 3, "inv.runs": 8}, "content": dict(CONTENT),
            "privileges": dict(PRIVILEGES), "authorisation": copy.deepcopy(AUTHORISATION), **changes}


def login():
    session = {"tokenStatus": 200, "loggedInUi": True, "issMatchesReceipt": True, "kidInReceipt": True, "api": {"status": 200}}
    result = {"steps": {
        "login": {**session, "alteredSignatureStatus": 401},
        "logout": {"idpLogoutStatus": 200, "clientIdSent": True, "postLogoutRedirectIsPortal": True, "backAtPortalLogin": True,
                   "backButtonShowsNoSession": True},
        "relogin": session, "expiry": {"expiredScreen": True, "loggedOutUi": True, "expiredTokenStatus": 401},
        "relogin-after-expiry": {**session, "expiresAtAdvanced": True}}, "error": None, "status": "PASS",
        "portal": f"https://{HOST}", "receiptIssuer": "https://idp.example", "startedAtUtc": at(10).isoformat(), "finishedAtUtc": at(30).isoformat(),
        "boundary": {"credentialExported": False, "argvHasNoCredential": True, "environmentHasNoCredential": True,
                     "childEnvAllowlisted": True, "recordedFields": portal.RECORDED_FIELDS}}
    result["checks"] = portal.verdict(result)
    return result


def nodes():
    row = {"heartbeatWireLatest": at(39.8).isoformat(), "resourceObservedAtLatest": at(39.7).isoformat(), "wirePollCount": 3,
           "distinctHeartbeatTimestamps": 3, "distinctResourceSnapshots": 2, "resourceErrorOrUnmeasured": False}
    return {"schemaVersion": "five-node-browser-acceptance:2", "timestamp": at(40).isoformat(), "status": "PASS", "fixtureOnly": False,
            "provenance": {"sourceRevision": SHA, "toolPath": "t", "toolSha256": hashlib.sha256(Path(five.__file__).read_bytes()).hexdigest()},
            "targetPortalUrl": f"https://{HOST}/studio", "expectedNodes": list(NODES),
            "details": {"nodeResources": {node: dict(row) for node in NODES}, "stableDOM": True, "staleWarning": None, "pageErrors": [],
                        "gatewayStatus": {"healthy": True}}}


class Folder:
    def __init__(self, path):
        self.path, self.site, self.raw, self.edit = path, Site(), {}, {}
        self.images, self.sha, self.now, self.hosted, self.given = dict(IMAGES), SHA, NOW, False, list(tool.ITEMS)
        self.raw = {"login": login(), "nodes": nodes(), "before": shot(30), "after": shot(50, counts={"public.projects": 4, "inv.runs": 8}),
                    "target": shot(70, instanceSha256="6" * 64, timeline=2, lastReplayAt=at(39).isoformat(), archiving=False),
                    "still": shot(80, counts={"public.projects": 5, "inv.runs": 8}),
                    "objectsSource": {"schemaVersion": tool.OBJECTS, "objects": {"one": {"bytes": 3, "sha256": "7" * 64}}},
                    "objectsTarget": {"schemaVersion": tool.OBJECTS, "objects": {"one": {"bytes": 3, "sha256": "7" * 64}}}}
        drill = {"targetTime": at(40).isoformat(), "backup": BACKUP}
        self.facts = {
            tool.BROWSER: {}, tool.RECOVERY: dict(drill),
            tool.OPERATIONAL: {**drill, "service": [{"check": name, "status": status, "at": at(75).isoformat()} for name, status in tool.SERVICE.items()]},
            tool.JOURNEY: {"runs": [{"node": node, "run": run} for node, run in zip(NODES, RUNS)], "developmentRun": RUNS[5],
                           "deployment": DEPLOYMENT, "recovery": {"failedRun": RUNS[6], "recoveredRun": RUNS[7]}}}
        self.names = {tool.BROWSER: ("login", "nodes"), tool.JOURNEY: (), tool.RECOVERY: ("before", "after", "target", "still"),
                      tool.OPERATIONAL: ("before", "after", "target", "still", "objectsSource", "objectsTarget")}
        self.confirmation = {"userId": USER, "confirmedAt": at(45).isoformat(), "checked": tool.CONFIRMED}

    def judge(self, **changes):
        digest = {}
        for name, value in self.raw.items():
            raw = json.dumps(value).encode()
            (self.path / f"{name}.json").write_bytes(raw)
            digest[name] = hashlib.sha256(raw).hexdigest()
        for item in self.given:
            document = {"schemaVersion": tool.SCHEMA, "item": item, "codeSha": SHA, "images": IMAGES, "environment": "production",
                        "syntheticData": False, "systemIdSha256": SYSTEM, "startedAt": at(0).isoformat(), "finishedAt": at(120).isoformat(),
                        "facts": {**self.facts[item], **{name: {"file": f"{name}.json", "sha256": digest[name]} for name in self.names[item]}}}
            if item == tool.BROWSER:
                document["confirmation"] = self.confirmation
            document.update(self.edit)
            (self.path / f"{item}.json").write_text(json.dumps(document), encoding="utf-8")
        manifest = self.path / "release.manifest"
        manifest.write_text(json.dumps({
            "schemaVersion": "role-release-inspection:1", "sourceSha": self.sha, "composeProject": "p", "alembicVersion": REVISION,
            "controlEpoch": EPOCH, "services": {name: {"container": "saintvision-"+name, "imageId": image} for name, image in self.images.items()},
            "configFiles": {}}), encoding="utf-8")
        return tool.judge(**{"folder": self.path, "manifest": manifest, "site": self.site, "code_sha": SHA, "committed": COMMITTED,
                             "now": self.now, "hosted": self.hosted, **changes})


@pytest.fixture
def folder(tmp_path):
    return Folder(tmp_path)


def test_complete_raw_facts_from_the_site_pass_and_say_what_they_cannot_prove(folder):
    results = folder.judge()
    assert {item: (row["status"], row["reason"]) for item, row in results.items()} == {item: ("PASS", None) for item in tool.ITEMS}
    assert results[tool.RECOVERY]["automatic"]["rpoSeconds"] == 11 * 60
    assert results[tool.OPERATIONAL]["automatic"]["rtoSeconds"] == 25 * 60
    # A person's word stands beside the measurement, on the one item that needs it.
    assert set(results[tool.BROWSER]["human"]) == {"confirmedBySha256", "confirmedAt"}
    assert all(row["human"] is None for item, row in results.items() if item != tool.BROWSER)
    assert all(row["limits"] == tool.LIMITS and row["rawFiles"] >= 1 for row in results.values())


def test_no_identifier_address_or_account_reaches_the_result(folder):
    text = json.dumps(folder.judge(), ensure_ascii=False)
    for private in (*NODES, *RUNS, USER, DEPLOYMENT, BACKUP, HOST, "idp.example", SYSTEM, EPOCH, *IMAGES.values(), str(folder.path)):
        assert private not in text


def test_a_missing_file_is_no_answer_and_a_missing_folder_is_a_failure(folder, tmp_path):
    folder.given = [tool.JOURNEY]
    assert set(folder.judge()) == {tool.JOURNEY}
    assert tool.judge(None, manifest=None, site=None, code_sha=SHA, committed=COMMITTED, now=NOW, hosted=False) == {}
    absent = folder.judge(folder=tmp_path / "absent")
    assert {row["status"] for row in absent.values()} == {"FAIL"} and set(absent) == set(tool.ITEMS)


@pytest.mark.parametrize("content", [b"", b"not json", b"[]", b"\xff\xfe", b'{"item":1,"item":2}', b"[" * 200000],
                         ids=["empty", "text", "list", "bytes", "twice", "deep"])
def test_an_unreadable_file_fails(folder, content):
    folder.given = []
    folder.judge()
    (folder.path / f"{tool.JOURNEY}.json").write_bytes(content)
    assert folder.judge()[tool.JOURNEY]["status"] == "FAIL"


@pytest.mark.parametrize("edit", [
    {"codeSha": "b" * 40}, {"codeSha": SHA[:12]}, {"images": {}}, {"images": {**IMAGES, "node": "sha256:" + "0" * 64}},
    {"environment": "disposable"}, {"environment": "ci"}, {"syntheticData": True}, {"syntheticData": 0}, {"systemIdSha256": "0" * 64},
    {"schemaVersion": "other:1"}, {"item": "x"}, {"verdict": "PASS"}, {"facts": None}, {"facts": {}}, {"facts": {"status": "PASS"}},
    {"startedAt": (COMMITTED - dt.timedelta(minutes=1)).isoformat()}, {"finishedAt": (NOW + dt.timedelta(minutes=1)).isoformat()},
    {"finishedAt": at(-1).isoformat()}, {"startedAt": "2027-01-05T09:00:00"}, {"startedAt": 5}, {"finishedAt": at(35).isoformat()},
])
def test_evidence_of_something_else_fails_every_item(folder, edit):
    folder.edit = edit
    results = folder.judge()
    assert {row["status"] for row in results.values()} == {"FAIL"} and set(results) == set(tool.ITEMS)


@pytest.mark.parametrize("change", [
    lambda f: setattr(f, "hosted", True), lambda f: setattr(f, "sha", "b" * 40), lambda f: f.images.update(worker="sha256:" + "0" * 64),
    lambda f: f.site.database.update(disposable=True), lambda f: f.site.database.update(recovering=True),
    lambda f: f.site.database.update(system="0" * 64), lambda f: f.site.database.update(epoch="0" * 36),
    lambda f: f.site.database.update(revision="0088_account_only"), lambda f: setattr(f, "now", NOW + dt.timedelta(days=15)),
])
def test_the_wrong_place_time_or_release_fails_every_item(folder, change):
    change(folder)
    assert {row["status"] for row in folder.judge().values()} == {"FAIL"}


@pytest.mark.parametrize("missing", ["manifest", "site", "code_sha", "committed"])
def test_nothing_is_judged_without_the_release_and_the_database(folder, missing):
    assert {row["status"] for row in folder.judge(**{missing: None}).values()} == {"FAIL"}


def fails(folder, item):
    results = folder.judge()
    assert results[item]["status"] == "FAIL" and results[item]["reason"]
    return results


@pytest.mark.parametrize("change", [
    lambda f: f.raw["login"]["steps"]["login"].update(alteredSignatureStatus=200),
    lambda f: f.raw["login"]["steps"].pop("expiry"), lambda f: f.raw["login"].update(error={"name": "timeout", "stage": "login"}),
    lambda f: f.raw["login"].update(portal="http://127.0.0.1:3100"), lambda f: f.raw["login"].update(portal="https://other.example"),
    lambda f: f.raw["login"]["boundary"].update(credentialExported=True), lambda f: f.raw["login"].update(note="x"),
    lambda f: f.raw["login"].update(startedAtUtc=at(-60).isoformat()),
    lambda f: f.raw["nodes"].update(fixtureOnly=True), lambda f: f.raw["nodes"].update(expectedNodes=NODES[:4]),
    lambda f: f.raw["nodes"].update(expectedNodes=NODES[:4] + NODES[:1]), lambda f: f.site.known.discard(NODES[2]),
    lambda f: f.raw["nodes"]["provenance"].update(sourceRevision="b" * 40), lambda f: f.raw["nodes"]["provenance"].update(toolSha256="0" * 64),
    lambda f: f.raw["nodes"]["details"]["nodeResources"].pop(NODES[0]),
    lambda f: f.raw["nodes"]["details"]["nodeResources"][NODES[0]].update(heartbeatWireLatest=at(30).isoformat()),
    lambda f: f.raw["nodes"]["details"]["nodeResources"][NODES[0]].update(heartbeatWireLatest=None),
    lambda f: f.raw["nodes"]["details"]["nodeResources"][NODES[4]].update(distinctHeartbeatTimestamps=1, distinctResourceSnapshots=1),
    lambda f: f.raw["nodes"]["details"]["nodeResources"][NODES[4]].update(wirePollCount=1),
    lambda f: f.raw["nodes"]["details"]["nodeResources"][NODES[4]].update(resourceErrorOrUnmeasured=True),
    lambda f: f.raw["nodes"]["details"].update(pageErrors=["x"]), lambda f: f.raw["nodes"]["details"].update(gatewayStatus={}),
    lambda f: setattr(f, "confirmation", None), lambda f: f.confirmation.update(checked=["login"]),
    lambda f: f.confirmation.update(confirmedAt=at(20).isoformat()), lambda f: f.confirmation.update(userId="usr_" + "0" * 26),
    lambda f: f.confirmation.update(confirmedAt=(NOW + dt.timedelta(hours=1)).isoformat()),
])
def test_browser_acceptance_needs_live_screens_five_fresh_nodes_and_a_person(folder, change):
    change(folder)
    results = fails(folder, tool.BROWSER)
    assert results[tool.RECOVERY]["status"] == "PASS"  # one bad item does not hide or spoil another


@pytest.mark.parametrize("change", [
    lambda f: f.facts[tool.JOURNEY]["runs"].pop(), lambda f: f.facts[tool.JOURNEY]["runs"][0].update(node=NODES[1]),
    lambda f: f.facts[tool.JOURNEY]["runs"][0].update(run=RUNS[1]), lambda f: f.site.known.discard(NODES[0]),
    lambda f: f.site.runs.pop(RUNS[0]), lambda f: f.site.runs[RUNS[0]].update(state="failed"),
    lambda f: f.site.runs[RUNS[0]].update(completed=None), lambda f: f.site.runs[RUNS[0]].update(created=at(-5)),
    lambda f: f.site.runs[RUNS[0]].update(nodes=[NODES[1]]), lambda f: f.site.runs[RUNS[0]].update(nodes=[NODES[0], NODES[1]]),
    lambda f: f.site.runs[RUNS[5]].update(workspace=False), lambda f: setattr(f.site, "deployed", None),
    lambda f: f.site.deployed.update(status="failed"), lambda f: f.site.deployed.update(environment="lab"),
    lambda f: f.site.deployed.update(votes=1), lambda f: f.site.deployed.update(deployed=at(-5)),
    lambda f: f.site.linked.clear(), lambda f: f.site.runs[RUNS[6]].update(state="succeeded"),
    lambda f: f.site.runs[RUNS[7]].update(state="running"), lambda f: f.site.runs[RUNS[6]].update(created=at(18)),
    lambda f: f.facts[tool.JOURNEY].update(status="PASS"),
])
def test_the_journey_is_read_from_the_operating_database(folder, change):
    change(folder)
    fails(folder, tool.JOURNEY)


@pytest.mark.parametrize("change", [
    lambda f: f.raw["target"].update(counts={"public.projects": 2, "inv.runs": 8}), lambda f: f.raw["target"]["content"].update({"inv.evidence": "0" * 64}),
    lambda f: f.raw["target"]["privileges"].update(table="0" * 64), lambda f: f.raw["target"]["authorisation"].update(roles="0" * 64),
    lambda f: f.raw["target"].update(instanceSha256="4" * 64), lambda f: f.raw["target"].update(timeline=1),
    lambda f: f.raw["target"].update(inRecovery=True), lambda f: f.raw["target"].update(lastReplayAt=None),
    lambda f: f.raw["target"].update(lastReplayAt=at(41).isoformat()), lambda f: f.raw["target"].update(lastReplayAt=at(34).isoformat()),
    lambda f: f.raw["target"].update(systemIdSha256="0" * 64), lambda f: f.raw["target"].update(revision="0088_account_only"),
    lambda f: f.raw["target"].update(counts={"public.projects": -1, "inv.runs": 8}), lambda f: f.raw["target"].update(verdict="PASS"),
    lambda f: f.raw["after"].update(counts=dict(f.raw["before"]["counts"])), lambda f: f.raw["before"]["content"].update({"inv.evidence": "unreadable:X"}),
    lambda f: f.raw["before"].update(archiving=False), lambda f: f.raw["still"].update(timeline=2), lambda f: f.raw["still"].update(instanceSha256="6" * 64),
    lambda f: f.site.database.update(timeline=2), lambda f: f.raw["before"].update(takenAt=at(45).isoformat()),
    lambda f: f.raw["after"].update(takenAt=at(35).isoformat()), lambda f: f.site.copy.update(offSite=False), lambda f: f.site.copy.update(verified=False),
    lambda f: f.site.copy.update(kind="logical"), lambda f: f.site.copy.update(completedAt=at(60)), lambda f: f.site.copy.update(retention=at(100)),
    lambda f: setattr(f.site, "copy", None),
])
def test_recovery_is_compared_again_and_must_be_a_separate_target(folder, change):
    change(folder)
    results = fails(folder, tool.RECOVERY)
    assert results[tool.OPERATIONAL]["status"] == "FAIL"


@pytest.mark.parametrize("change", [
    lambda f: f.raw["objectsTarget"]["objects"]["one"].update(sha256="0" * 64), lambda f: f.raw["objectsTarget"]["objects"].clear(),
    lambda f: f.facts[tool.OPERATIONAL]["service"].pop(), lambda f: f.facts[tool.OPERATIONAL]["service"][0].update(status=503),
    lambda f: f.facts[tool.OPERATIONAL]["service"][0].update(at=at(45).isoformat()),
    # After the failure, but before the target was restored: something else answered.
    lambda f: f.facts[tool.OPERATIONAL]["service"][0].update(at=at(65).isoformat()),
    lambda f: f.facts[tool.OPERATIONAL]["service"][0].update(at=at(70).isoformat()),
    lambda f: f.facts[tool.OPERATIONAL]["service"][0].update(at=at(111).isoformat()),
])
def test_operational_targets_need_the_files_and_the_service_too(folder, change):
    change(folder)
    results = fails(folder, tool.OPERATIONAL)
    assert results[tool.RECOVERY]["status"] == "PASS"


SHOTS = ("before", "after", "target", "still")


@pytest.mark.parametrize("change", [
    lambda s: s["counts"].pop("inv.runs"), lambda s: s["counts"].update({"inv.other": 1}),
    lambda s: s["content"].pop("inv.evidence"), lambda s: s["content"].update({"inv.other": "5" * 64}), lambda s: s.update(content={}),
    lambda s: s["privileges"].pop("column"), lambda s: s["privileges"].update(column="x"), lambda s: s["privileges"].update(tableGrantCount="0"),
    lambda s: s["authorisation"].pop("policies"), lambda s: s["authorisation"].update(policies="unreadable:InsufficientPrivilege"),
    lambda s: s["authorisation"].pop("counts"), lambda s: s["authorisation"]["counts"].update(policies=None),
    lambda s: s["authorisation"]["counts"].update(rowSecurity=0),
])
@pytest.mark.parametrize("where", [SHOTS, SHOTS[:1], SHOTS[2:3]], ids=["everywhere", "source", "target"])
def test_a_table_or_permission_left_out_fails_even_when_every_record_leaves_it_out(folder, change, where):
    for name in where:
        change(folder.raw[name])
    results = fails(folder, tool.RECOVERY)
    assert results[tool.OPERATIONAL]["status"] == "FAIL"


def test_a_handed_over_pass_is_confirmed_only_by_the_same_raw_files(folder):
    first = json.loads(json.dumps(folder.judge()))
    assert all(tool.well_formed(item, row) and tool.confirmed(item, row, folder.judge()) for item, row in first.items())
    for item, row in first.items():
        assert not tool.confirmed(item, row, {})
        for key in tool.REPEATED:
            assert not tool.confirmed(item, {**row, key: "other"}, folder.judge())
            assert not tool.confirmed(item, {name: value for name, value in row.items() if name != key}, folder.judge())
    folder.site.runs.pop(RUNS[0])  # the database no longer supports it
    assert not tool.confirmed(tool.JOURNEY, first[tool.JOURNEY], folder.judge())


@pytest.mark.parametrize(("item", "change"), [
    (tool.JOURNEY, lambda r: r.update(automatic={"nodes": 5})), (tool.JOURNEY, lambda r: r["automatic"].update(nodes=4)),
    (tool.JOURNEY, lambda r: r["automatic"].update(developmentRun=False)), (tool.JOURNEY, lambda r: r["automatic"].update(deploymentVotes=1)),
    (tool.JOURNEY, lambda r: r.update(human={"confirmedAt": at(45).isoformat()})), (tool.JOURNEY, lambda r: r.pop("measuredFrom")),
    (tool.JOURNEY, lambda r: r.update(measuredTo=r["measuredFrom"])), (tool.JOURNEY, lambda r: r.update(limits=["x"])),
    (tool.JOURNEY, lambda r: r.update(measuredFrom=(NOW - dt.timedelta(days=9)).isoformat())),
    (tool.JOURNEY, lambda r: r.update(automatic=None)), (tool.JOURNEY, lambda r: r.update(rawSha256=None)),
    (tool.RECOVERY, lambda r: r["automatic"].update(rpoSeconds=901)), (tool.RECOVERY, lambda r: r["automatic"].update(targetRpoSeconds=9000)),
    (tool.RECOVERY, lambda r: r["automatic"].update(targetTime=at(-5).isoformat())),
    (tool.OPERATIONAL, lambda r: r["automatic"].update(rtoSeconds=3601)), (tool.OPERATIONAL, lambda r: r["automatic"].pop("objects")),
    (tool.BROWSER, lambda r: r.update(human=None)), (tool.BROWSER, lambda r: r["human"].update(confirmedBySha256=USER)),
    (tool.BROWSER, lambda r: r["human"].update(confirmedAt=at(20).isoformat())),
])
def test_a_pass_without_what_the_judge_writes_is_not_well_formed(folder, item, change):
    row = json.loads(json.dumps(folder.judge()[item]))
    assert tool.well_formed(item, row)
    change(row)
    assert not tool.well_formed(item, row)


def test_a_changed_raw_file_or_a_path_out_of_the_folder_fails(folder):
    folder.judge()
    (folder.path / "target.json").write_text(json.dumps(shot(70)), encoding="utf-8")
    kept = {item: json.loads((folder.path / f"{item}.json").read_text(encoding="utf-8")) for item in tool.ITEMS}
    arguments = {"manifest": folder.path / "release.manifest", "site": folder.site, "code_sha": SHA, "committed": COMMITTED, "now": NOW, "hosted": False}
    assert tool.judge(folder.path, **arguments)[tool.RECOVERY]["status"] == "FAIL"
    outside = copy.deepcopy(kept[tool.RECOVERY])
    outside["facts"]["target"]["file"] = "../target.json"
    (folder.path / f"{tool.RECOVERY}.json").write_text(json.dumps(outside), encoding="utf-8")
    assert "표시" in tool.judge(folder.path, **arguments)[tool.RECOVERY]["reason"]


def test_an_unexpected_error_never_prints_what_it_met(folder, monkeypatch):
    def broken(*_):
        raise RuntimeError(f"no route to {HOST}")
    monkeypatch.setitem(tool.JUDGES, tool.JOURNEY, broken)
    row = folder.judge()[tool.JOURNEY]
    assert row["status"] == "FAIL" and HOST not in json.dumps(row)


@pytest.mark.parametrize(("name", "disposable"), [
    ("inv_test_0123", True), ("invdev", True), ("card151_pitr_x", True), ("site_ci", True), ("inv_drill_00", True),
    ("saintvision", False), ("saintvision_latest", False)])
def test_disposable_database_names_are_recognised(name, disposable):
    assert bool(tool.DISPOSABLE.search(name)) is disposable


def test_the_objectives_are_the_products_own():
    from saintvision.db.models import operations_pilot
    assert (tool.TARGET_RPO_SECONDS, tool.TARGET_RTO_SECONDS) == (operations_pilot.TARGET_RPO_SECONDS, operations_pilot.TARGET_RTO_SECONDS)


def test_the_object_inventory_reads_every_file_and_never_overwrites(tmp_path, capsys):
    source, out = tmp_path / "copy", tmp_path / "objects.json"
    (source / "deep").mkdir(parents=True)
    (source / "deep/one").write_bytes(b"abc")
    assert tool.main(["objects", "--folder", str(source), "--out", str(out)]) == 0
    assert tool._objects(json.loads(out.read_text(encoding="utf-8"))) == {"deep/one": {"bytes": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}}
    assert tool.main(["objects", "--folder", str(source), "--out", str(out)]) == 2


def test_a_failed_snapshot_prints_no_address(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SITE", f"postgresql://someone:word@{HOST}:1/db?connect_timeout=1")
    assert tool.main(["snapshot", "--dsn-env", "SITE", "--out", str(tmp_path / "s.json")]) == 2
    printed = "".join(capsys.readouterr())
    assert HOST not in printed and "someone" not in printed and not (tmp_path / "s.json").exists()


@pytest.mark.parametrize("name", ["control-plane", "worker", "observer", "minio"])
def test_site_rejects_external_product_container(folder, name):
    folder.judge()
    path = folder.path / "release.manifest"
    data = json.loads(path.read_text())
    data["services"][name].update(external=True, repoDigest="example/store@sha256:" + "a"*64)
    if name == "minio":
        data["services"][name]["container"] = "saintvision-worker"
    path.write_text(json.dumps(data))
    with pytest.raises(tool.Refused):
        tool.approved_images(path, SHA, {"revision": REVISION, "epoch": EPOCH})


def test_site_requires_observer(folder):
    folder.judge()
    path = folder.path / "release.manifest"
    data = json.loads(path.read_text())
    del data["services"]["observer"]
    path.write_text(json.dumps(data))
    with pytest.raises(tool.Refused):
        tool.approved_images(path, SHA, {"revision": REVISION, "epoch": EPOCH})
