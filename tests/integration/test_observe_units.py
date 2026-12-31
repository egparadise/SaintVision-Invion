"""현장 명령의 계산과 거절을 DB와 서버 없이 확인한다."""
import ast
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import observe_five_nodes as tool

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
NODES = [{"label": f"PC{i}", "nodeId": f"nod_{i}"} for i in range(1, 6)]
linux = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="파일 권한은 Linux에서만 본다")


def series(total=80.0, every=0.5, cut=10.0, db_off=55.0, api_off=55.2, back=None, hole=None, drop=()):
    """PC1만 cut초에 신호가 끊긴다. 다른 노드는 계속 신호를 보낸다."""
    records, t = [], 0.0
    while t < total:
        for source, shift in (("DB", 0.02), ("API", 0.05)):
            at = t + shift
            if source in drop or hole and hole[0] <= at <= hole[1]:
                records.append({"source": source, "ok": False, "error": "끊김", "started": t, "ended": at})
                continue
            nodes = {}
            for n in NODES:
                off = n["nodeId"] == "nod_1" and at >= (db_off if source == "DB" else api_off) and (
                    back is None or at < back)
                beat = at if n["nodeId"] != "nod_1" or at < cut or back is not None and at >= back else cut
                stamp = T0 + timedelta(seconds=beat)
                status = "offline" if off else "online"
                nodes[n["nodeId"]] = (status, stamp) if source == "DB" else {
                    "status": "lost" if off else "active", "reason": "offline" if off else "ready",
                    "kernelStatus": status, "heartbeat": stamp}
            records.append({"source": source, "ok": True, "started": t, "ended": at, "nodes": nodes,
                            **({"now": T0 + timedelta(seconds=at)} if source == "DB" else {})})
        t += every
    return records


def run(records, total=80.0):
    results, episodes, lost = tool.analyse(NODES, [], records, total)
    return tool.verdict_code(results), results, episodes, lost


def test_cut_within_sixty_seconds_uses_the_later_of_db_and_api():
    code, results, (episode,), lost = run(series())
    assert code == tool.EXIT_UNKNOWN, results                       # 복귀를 보지 못했다.
    assert episode["verdict"] == tool.OK and episode["backVerdict"] == tool.UNKNOWN
    assert lost == {"DB": [], "API": []}
    assert episode["seconds"] == pytest.approx(45.55, abs=0.1)     # API 표본이 더 늦다.
    assert episode["dbBackAt"] is None


def test_cut_and_return():
    code, _, (episode,), _ = run(series(back=70.0))
    assert code == tool.EXIT_OK
    assert episode["dbBackAt"] and episode["apiBackAt"]


@pytest.mark.parametrize("db_off,api_off", [(71.0, 55.2), (55.0, 71.0)])
def test_over_sixty_seconds_fails_whichever_side_is_late(db_off, api_off):
    code, _, (episode,), _ = run(series(db_off=db_off, api_off=api_off))
    assert code == tool.EXIT_BAD and episode["verdict"] == tool.BAD


def test_unread_interval_is_never_a_pass():
    code, _, (episode,), lost = run(series(hole=(30.0, 34.0)))
    assert code == tool.EXIT_UNKNOWN and episode["verdict"] == tool.UNKNOWN
    assert lost["DB"][0]["seconds"] > 4 and lost["DB"][0]["errors"] == ["끊김"]


def test_unread_interval_cannot_hide_a_certain_failure():
    code, _, (episode,), _ = run(series(db_off=75.0, api_off=75.0, hole=(30.0, 34.0)))
    assert code == tool.EXIT_BAD and episode["verdict"] == tool.BAD


def test_hole_over_the_limit_moment_stays_unknown():
    code, _, (episode,), _ = run(series(db_off=65.0, api_off=65.0, hole=(64.0, 72.0)))
    assert code == tool.EXIT_UNKNOWN and episode["verdict"] == tool.UNKNOWN


def test_no_api_samples_is_unknown():
    code, results, episodes, _ = run(series(drop=("API",)))
    assert code == tool.EXIT_UNKNOWN and episodes == []


def test_silence_still_online_after_sixty_seconds_fails():
    code, results, episodes, _ = run(series(db_off=999, api_off=999))
    assert code == tool.EXIT_BAD and not episodes


def test_samples_that_end_during_silence_are_unknown():
    assert run(series(total=40.0, db_off=999, api_off=999), 40.0)[0] == tool.EXIT_UNKNOWN


def test_already_offline_at_start_is_unknown():
    code, _, episodes, _ = run(series(db_off=0, api_off=0))
    assert code == tool.EXIT_UNKNOWN and episodes == []


def test_offline_only_in_api_fails():
    assert run(series(db_off=999, api_off=50.0, back=60.0))[0] == tool.EXIT_BAD


def test_missing_and_extra_nodes_fail_in_samples():
    records = series(cut=999, db_off=999, api_off=999)
    assert run(records)[0] == tool.EXIT_OK
    for record in records:
        record["nodes"]["nod_9"] = record["nodes"].pop("nod_5")
    code, results, _, _ = run(records)
    assert code == tool.EXIT_BAD
    assert any("nod_9" in r["detail"] for r in results) and any(r["target"] == "PC5" for r in results)


def test_only_select_and_get_are_in_the_file():
    tree = ast.parse(Path(tool.__file__).read_text("utf-8"))
    texts = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    writes = re.compile(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|MERGE|ALTER|CREATE|DROP|GRANT|REVOKE|COPY|CALL|LOCK TABLE|NOTIFY"
                        r"|pg_try_advisory\w*|pg_advisory\w*|nextval|FOR (?:UPDATE|SHARE))\b")
    assert [t for t in texts if writes.search(t)] == []
    assert not {"PUT", "PATCH", "DELETE"} & set(texts)
    assert texts.count("POST") == 1       # 로그인 창의 토큰 응답을 고르는 비교 하나뿐이다.
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    requests = [c for c in calls if c.func.attr == "request"]
    assert [c.args[0].value for c in requests] == ["GET"]
    for call in (c for c in calls if c.func.attr == "execute"):
        first = call.args[0]
        text = first.value if isinstance(first, ast.Constant) else getattr(tool, first.id)
        assert text.strip().startswith("SELECT ")
    assert not {"commit", "executemany", "copy"} & {c.func.attr for c in calls}


def test_other_paths_are_not_sent():
    api = tool.Api(None)
    for path in ("/v1/operations/kill-switch", "/v1/nodes", "/v1/nodes/a/offers", "/v1/nodes/../x", "//x/v1/nodes?limit=1"):
        with pytest.raises(tool.ReadFailed):
            api.get(path)


@pytest.mark.parametrize("argv", [
    ["check", "--token", "SECRETVALUE"], ["SECRETVALUE"], ["sample", "--seconds", "SECRETVALUE"], []])
def test_wrong_arguments_are_refused_without_repeating_them(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        tool.main(argv)
    seen = capsys.readouterr()
    assert stop.value.code == tool.EXIT_REFUSED and "SECRETVALUE" not in seen.out + seen.err


@pytest.mark.parametrize("seconds,every", [("9", "0.5"), ("241", "0.5"), ("60", "0.49"), ("60", "0.81"), ("60", "nan")])
def test_interval_and_duration_limits(seconds, every, capsys):
    assert tool.main(["sample", "--candidate", "c", "--site", "x", "--out", "y", "--seconds", seconds, "--every", every]) == tool.EXIT_REFUSED
    assert "만 됨" in capsys.readouterr().out


@pytest.mark.parametrize("change", [
    lambda v: v["nodes"].pop(), lambda v: v["nodes"].append(dict(v["nodes"][0])),
    lambda v: v["nodes"][0].update(nodeId="nod_2"), lambda v: v["nodes"][0].update(endpoint="x"),
    lambda v: v["nodes"][0].update(certificateSha256="A" * 64), lambda v: v.update(retired=["nod_1"]),
    lambda v: v["nodes"][0].update(cpuMillis=True), lambda v: v["nodes"][0].update(certificateNotAfter="내일")])
def test_wrong_expected_list_is_refused(change):
    value = json.loads(json.dumps({"nodes": NODES}))
    tool.expected_nodes(value)
    change(value)
    with pytest.raises(tool.Refused):
        tool.expected_nodes(value)


def test_moment_needs_a_zone():
    assert tool.moment("2026-01-01T09:00:00.12345+09:00") == tool.moment("2026-01-01T00:00:00.123450Z")
    with pytest.raises(ValueError):
        tool.moment("2026-01-01T00:00:00")


@linux
def test_private_folder_and_files(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    with pytest.raises(tool.Refused, match="0700"):
        tool.private_dir(folder, "--site")
    folder.chmod(0o700)
    secret = folder / "token"
    secret.write_text("x" * 40)
    secret.chmod(0o640)
    with pytest.raises(tool.Refused, match="0600"):
        tool.private_file(folder, "token")
    secret.chmod(0o600)
    assert tool.private_file(folder, "token") == b"x" * 40
    (folder / "link").symlink_to(secret)
    with pytest.raises(tool.Refused):
        tool.private_file(folder, "link")
    (tmp_path / "again").symlink_to(folder)
    with pytest.raises(tool.Refused):
        tool.private_dir(tmp_path / "again", "--site")
    (tmp_path / ".git").mkdir()
    with pytest.raises(tool.Refused, match="Git"):
        tool.private_dir(folder, "--out")


def test_changed_login_tool_is_not_loaded(tmp_path):
    with pytest.raises(tool.Refused, match="없음"):
        tool.load_login(tmp_path)
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/verify_portal_login_acceptance.py").write_text("raise SystemExit('불림')")
    with pytest.raises(tool.Refused, match="다름"):
        tool.load_login(tmp_path)


def test_no_refresh_password_or_client_login_is_in_the_file():
    text = Path(tool.__file__).read_text("utf-8")
    for word in ("grant_type", "client_secret", "getpass", "device_code", "redirect_uri", "storage_state", "input("):
        assert word not in text


def test_late_online_that_returns_before_the_end_fails():
    """Codex 1 검토 사례: 65초 동안 신호가 없어도 양쪽이 online이다가 돌아온다."""
    code, results, episodes, _ = run(series(db_off=999, api_off=999, back=75.0))
    assert code == tool.EXIT_BAD and episodes == []
    assert {r["item"] for r in results if r["verdict"] == tool.BAD} == {"DB 신호 나이", "API 신호 나이"}


@pytest.mark.parametrize("stay,expected", [("offline", tool.BAD), (None, tool.UNKNOWN), ("quarantined", tool.BAD)])
def test_return_seen_only_in_the_database_is_not_a_pass(stay, expected):
    records = series(back=70.0)
    for r in records:
        if r["source"] == "API" and r["ended"] > 70:
            r["nodes"]["nod_1"]["kernelStatus"] = stay
    code, _, (episode,), _ = run(records)
    assert code == (tool.EXIT_BAD if expected == tool.BAD else tool.EXIT_UNKNOWN)
    assert episode["backVerdict"] == expected
    assert episode["dbBackAt"] and episode["apiBackAt"] is None


def test_api_return_not_yet_seen_at_the_end_is_unknown():
    records = series(total=71.0, back=70.0)
    for r in records:
        if r["source"] == "API" and r["ended"] > 70:
            r["nodes"]["nod_1"]["kernelStatus"] = "offline"
    code, _, (episode,), _ = run(records, 71.0)
    assert code == tool.EXIT_UNKNOWN and episode["backVerdict"] == tool.UNKNOWN


def test_quarantine_is_not_a_return_in_the_database():
    records = series(back=70.0)
    for r in records:
        if r["source"] == "DB" and r["ended"] > 70:
            r["nodes"]["nod_1"] = ("quarantined", r["nodes"]["nod_1"][1])
    code, _, (episode,), _ = run(records)
    assert code == tool.EXIT_BAD and episode["dbBackAt"] is None


def test_api_that_shows_offline_first_keeps_its_first_sample():
    code, _, (episode,), _ = run(series(api_off=51.0, back=70.0))
    assert code == tool.EXIT_OK
    assert tool.moment(episode["apiOfflineFirstSeenAt"]) == T0 + timedelta(seconds=51.05)
    assert tool.moment(episode["endAt"]) == T0 + timedelta(seconds=55.02)      # 늦은 쪽은 DB다.


def test_two_cuts_are_paired_separately():
    """한 노드가 두 번 끊긴다. 두 번째에는 API가 먼저 offline을 보인다."""
    records = series(total=200.0, back=70.0)
    for r in records:
        at = r["ended"]
        if at < 90:
            continue
        off = (at >= 140 if r["source"] == "DB" else at >= 137) and at < 150
        beat = T0 + timedelta(seconds=90 if at < 150 else at)
        if r["source"] == "DB":
            r["nodes"]["nod_1"] = ("offline" if off else "online", beat)
        else:
            r["nodes"]["nod_1"].update(kernelStatus="offline" if off else "online", heartbeat=beat)
    code, results, episodes, _ = run(records, 200.0)
    assert code == tool.EXIT_OK, results
    assert [e["seconds"] for e in episodes] == [pytest.approx(45.55, abs=0.1), pytest.approx(50.02, abs=0.1)]
    assert tool.moment(episodes[1]["apiOfflineFirstSeenAt"]) == T0 + timedelta(seconds=137.05)


def test_the_screen_is_checked_like_the_file(tmp_path, monkeypatch, capsys):
    """화면에 비밀 값이 나오려 하면 그 줄을 내지 않고 멈춘다."""
    class Site:
        secrets, issued = {"postgresql://secret"}, None

        def __init__(self, _folder):
            pass

        def forget(self):
            pass

    class Output(tool.Output):
        def __init__(self, _folder, site):
            self.site = site

        def close(self):
            pass

    monkeypatch.setattr(tool.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(tool, "Site", Site)
    monkeypatch.setattr(tool, "Output", Output)
    monkeypatch.setattr(tool, "log_in", lambda site, candidate, say: say("먼저 나온 글 postgresql://secret 뒤"))
    assert tool.main(["check", "--candidate", "c", "--site", "s", "--out", "o"]) == tool.EXIT_REFUSED
    assert "secret" not in capsys.readouterr().out


@pytest.mark.parametrize("source", ["DB", "API"])
@pytest.mark.parametrize("value", [None, "unknown"])
def test_a_read_without_a_state_is_unknown(source, value):
    """Codex 1 검토 사례: 읽기는 성공했지만 상태가 없다."""
    records = series(cut=999, db_off=999, api_off=999)
    for r in records:
        if r["source"] == source:
            node = r["nodes"]["nod_1"]
            r["nodes"]["nod_1"] = (value, node[1]) if source == "DB" else {**node, "kernelStatus": value}
    code, results, _, _ = run(records)
    assert code == tool.EXIT_UNKNOWN
    assert not any(r["target"] == "PC1" and r["verdict"] == tool.OK for r in results)


def check_round(change):
    """check 한 회차. change(before, after)로 두 시점의 DB 값을 바꾼다."""
    import copy
    from types import SimpleNamespace

    def row(node_id, beat):
        return {"node_id": node_id, "now": T0, "status": "online", "heartbeat_at": T0 - timedelta(seconds=beat),
                "recovery_epoch": "e", "channel_epoch": "e", "observed_version": 1, "version": 1,
                "observed_certificate": "a" * 64, "certificate_sha256": "a" * 64, "enabled": True,
                "certificate_not_after": T0 + timedelta(days=5), "snapshot_epoch": "e", "snapshot_version": 1,
                "received_at": T0, "snapshot": {}}

    before = {"epoch": "e", "nodes": {n["nodeId"]: row(n["nodeId"], 1) for n in NODES}, "resources": [], "observers": [7]}
    after = copy.deepcopy(before)
    change(before, after, row)
    found = []
    site = SimpleNamespace(nodes=NODES, retired=["nod_old"], project=None)
    api = {n["nodeId"]: {"status": "active", "reason": "ready", "kernelStatus": "online",
                         "heartbeat": T0 - timedelta(seconds=1)} for n in NODES}
    tool.judge_round(site, {"before": before, "after": after, "api": api, "errors": [], "details": {}, "usage": {},
                            "certificates": None}, lambda *a: found.append(a))
    return {(who, item) for who, item, verdict, _ in found if verdict == tool.BAD and item != "자원 값 시각"
            and item not in ("CPU", "메모리")}


def test_the_plain_round_is_fine():
    assert check_round(lambda *_: None) == set()


@pytest.mark.parametrize("side", [0, 1])
def test_both_database_reads_are_checked(side):
    """Codex 1 검토 사례: API를 읽은 뒤에 처음 나타난 노드와 다시 열린 물러난 통로."""
    def extra(*reads):
        reads[side]["nodes"]["nod_9"] = reads[2]("nod_9", 1)

    def reopened(*reads):
        reads[side]["nodes"]["nod_old"] = {**reads[2]("nod_old", 1), "status": "offline"}

    def late(*reads):
        reads[side]["nodes"]["nod_2"].update(heartbeat_at=T0 - timedelta(seconds=61))

    def closed(*reads):
        reads[side]["nodes"]["nod_3"].update(enabled=False)

    assert check_round(extra) == {("공통", "DB 노드 목록")}
    assert check_round(reopened) == {("공통", "물러난 노드")}
    assert {("공통", "overdueOnline"), ("PC2", "신호 나이")} <= check_round(late)
    assert check_round(closed) == {("PC3", "노드 통로")}
