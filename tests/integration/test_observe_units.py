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

        def __init__(self, _folder, _parts):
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
    shown = capsys.readouterr().out
    assert "secret" not in shown and "먼저 나온 글" not in shown and "예상하지 못한 오류" not in shown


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


def one_side_late(side, until):
    """Codex 1 재검토 사례: 65초에 한쪽이 돌아온 뒤 다른 쪽은 until까지 offline이다."""
    records = series(total=80.0, back=65.0)
    for r in records:
        if r["source"] == side and 65.0 <= r["ended"] < until:
            node = r["nodes"]["nod_1"]
            r["nodes"]["nod_1"] = ("offline", node[1]) if side == "DB" else {**node, "kernelStatus": "offline"}
    return records


@pytest.mark.parametrize("side", ["DB", "API"])
@pytest.mark.parametrize("until,expected", [(66.5, tool.OK), (72.0, tool.BAD), (999.0, tool.BAD)])
def test_return_times_may_not_differ_by_more_than_two_seconds(side, until, expected):
    code, results, (episode,), _ = run(one_side_late(side, until))
    assert episode["backVerdict"] == expected, results
    assert code == (tool.EXIT_OK if expected == tool.OK else tool.EXIT_BAD)


@pytest.mark.parametrize("side", ["DB", "API"])
def test_a_gap_after_the_first_return_leaves_it_unknown(side):
    records = [{"source": side, "ok": False, "error": "끊김", "started": r["started"], "ended": r["ended"]}
               if r["source"] == side and 65.0 <= r["ended"] < 72.0 else r for r in series(back=65.0)]
    code, _, (episode,), _ = run(records)
    assert code == tool.EXIT_UNKNOWN and episode["backVerdict"] == tool.UNKNOWN


@pytest.mark.parametrize("api_back,db_back,late,error,expected", [
    (65.05, 67.15, 66.65, 0.0, tool.UNKNOWN), (65.05, 67.15, 66.65, 0.15, tool.UNKNOWN),   # Codex 1 재검토 사례
    (67.15, 65.05, 66.65, 0.0, tool.UNKNOWN), (67.15, 65.05, 66.65, 0.15, tool.UNKNOWN),
    (65.0, 66.8, 66.3, 0.15, tool.OK), (65.0, 66.9, 66.4, 0.15, tool.UNKNOWN), (66.9, 65.0, 66.4, 0.15, tool.UNKNOWN),
    (65.0, 67.6, 67.1, 0.15, tool.UNKNOWN), (65.0, 67.7, 67.2, 0.15, tool.BAD), (67.7, 65.0, 67.2, 0.15, tool.BAD),
    (67.6, 65.0, 67.1, 0.15, tool.UNKNOWN)])
def test_the_two_second_rule_counts_the_clock_error_both_ways(api_back, db_back, late, error, expected):
    """late는 늦게 돌아온 쪽이 마지막으로 offline이던 표본이다. API 시각에는 오차를 더해 넘긴다."""
    def rows(back, shift):
        return [(at + shift, "online" if at >= back else "offline", None, None) for at in (64.0, late, back)]

    verdict, _ = tool.judge_return(db_back, api_back + error, rows(db_back, 0.0), rows(api_back, error), error)
    assert verdict == expected


def test_the_clock_error_cannot_turn_a_late_return_into_a_pass():
    """records_from_parts를 지난 값으로도 같은 판정이 나온다."""
    db_rows, api_rows = [], []
    for r in series(total=80.0, back=65.0):
        if r["source"] == "API":
            api_rows.append(r)
            continue
        at, nodes = r["ended"], dict(r["nodes"])
        if 65.0 <= at < 67.0:
            nodes["nod_1"] = ("offline", nodes["nod_1"][1])
        r.update(ended=at + 0.13, now=r["now"] + timedelta(seconds=0.13))
        db_rows.append({**r, "read": {"now": r["now"], "nodes": {
            k: {"status": s, "heartbeat_at": b} for k, (s, b) in nodes.items()}}})
    for error in (0.0, 0.15):
        records = tool.records_from_parts(db_rows, api_rows, 0.0, error, 80.0)
        _, (episode,), _ = tool.analyse(NODES, [], records, 80.0, error)
        assert episode["backVerdict"] == tool.UNKNOWN


@pytest.mark.parametrize("cut,error,expected", [
    (10.12, 0.0, tool.UNKNOWN), (10.12, 0.15, tool.UNKNOWN),      # Codex 1 재검토 사례: 마지막 online은 신호 뒤 59.93초
    (9.95, 0.15, tool.UNKNOWN), (9.70, 0.15, tool.BAD), (9.90, 0.0, tool.BAD)])
def test_an_unread_interval_needs_the_earliest_time_to_be_over_the_limit(cut, error, expected):
    """빈 구간이 있을 때는 시계 오차를 빼도 60초 뒤에 online이던 표본이 있어야 다름이다."""
    records = series(total=85.0, cut=cut, db_off=69.0, api_off=70.4, back=75.0, hole=(45.0, 48.0))
    db_rows = [{**r, "read": {"now": r["now"], "nodes": {
        k: {"status": s, "heartbeat_at": b} for k, (s, b) in r["nodes"].items()}}} if r["ok"] else r
        for r in records if r["source"] == "DB"]
    moved = tool.records_from_parts(db_rows, [r for r in records if r["source"] == "API"], 0.0, error, 85.0)
    results, (episode,), _ = tool.analyse(NODES, [], moved, 85.0, error)
    assert episode["verdict"] == expected
    assert tool.verdict_code(results) == (tool.EXIT_BAD if expected == tool.BAD else tool.EXIT_UNKNOWN)


def output_for(folder, login):
    from types import SimpleNamespace

    folder.mkdir(mode=0o700)
    return tool.Output(folder, SimpleNamespace(
        secrets=set(), issued=None, login=login, nodes=NODES, digest="0" * 64))


@pytest.mark.parametrize("login,code", [({"loggedOut": True}, 0), ({"loggedOut": False}, 3), ({}, 3)])
def test_an_unconfirmed_logout_is_never_exit_zero(tmp_path, login, code):
    shown, output = [], output_for(tmp_path / "out", login)
    good = [{"target": "PC1", "item": "x", "verdict": tool.OK, "detail": ""}]
    assert tool.finish(output, shown.append, "check", good, {}) == code
    assert tool.Part(output, "api", "r", "check").close(shown.append, 1.0, True, 0, login) == code
    output.close()
    assert ("로그아웃됐는지 확인하지 못함" in "\n".join(shown)) == (code == 3)
    assert "지웠" not in "\n".join(shown)
    saved = json.loads(next((tmp_path / "out").glob("*.json")).read_text("utf-8"))
    assert saved["exitCode"] == code


# ------------------------------------------------------------------ 두 PC로 나눈 기록

def private(path, value):
    path.write_text(json.dumps(value), "utf-8")
    path.chmod(0o600)


@pytest.fixture
def pair(tmp_path):
    """DB 기록과 API 기록을 실제 파일로 만들고 compare를 부른다. API는 begin초 뒤에 시작한다."""
    from types import SimpleNamespace

    site, out = tmp_path / "site", tmp_path / "out"
    site.mkdir(mode=0o700)
    out.mkdir(mode=0o700)
    private(site / "nodes.json", {"nodes": NODES})
    private(site / "api.json", {"baseUrl": "https://portal.test:9443", "tenantId": "00000000-0000-4000-8000-000000000001"})

    def full(record):
        at, nodes = record["now"], {}
        for node_id, (status, beat) in record["nodes"].items():
            nodes[node_id] = {
                "node_id": node_id, "now": at, "status": status, "heartbeat_at": beat, "recovery_epoch": "e",
                "channel_epoch": "e", "observed_version": 1, "version": 1, "observed_certificate": "a" * 64,
                "certificate_sha256": "a" * 64, "enabled": True, "certificate_not_after": T0 + timedelta(days=5),
                "snapshot_epoch": "e", "snapshot_version": 1, "received_at": at, "snapshot": {}, "clock_skew_seconds": None}
        return {"now": at, "epoch": "e", "nodes": nodes, "resources": [], "observers": [7]}

    def write(kind, rows, seconds, mode="sample", run="run-1", wall=0.0, login=None):
        output = tool.Output(out, tool.Site(site, ()))
        part = tool.Part(output, kind, run, mode)
        for row in rows:
            part.write(row)
        shown = []
        part.close(shown.append, seconds, True, 0, login)
        output.close()
        return out / part.name, re.search(r"[0-9a-f]{64}", shown[0]).group()

    def make(begin=7.0, skew=0.3, db_skew=0.0, records=None, clock=True, mode="sample", jump=0.0, **names):
        records = series(total=110.0, cut=20.0, db_off=65.0, api_off=65.2, back=80.0) if records is None else records

        def wall(record, by):          # by는 그때의 시계 차이. 도중에 뛰면 뛴 뒤의 기록에만 더한다.
            return {**record, "wallStarted": T0 + timedelta(seconds=record["started"] + by),
                    "at": T0 + timedelta(seconds=record["ended"] + by)}

        db = [wall({"source": "DB", "ok": r["ok"], "started": r["started"], "ended": r["ended"],
                    **({"read": full(r)} if r["ok"] else {"error": r["error"]})},
                   db_skew + (names.get("db_jump", 0.0) if r["started"] > 50 else 0.0))
              for r in records if r["source"] == "DB"]

        def shifted(record):
            late = jump if begin + 45.5 < record["started"] < begin + names.get("jump_end", 999.0) else 0.0
            row = wall(record, skew + late)
            return {**row, "started": row["started"] - begin, "ended": row["ended"] - begin}

        def probe(at):
            return shifted({"started": at, "ended": at + 0.02, "observed": T0 + timedelta(seconds=at + 0.01)})

        api = [shifted(r) for r in records if r["source"] == "API" and r["started"] >= begin]
        if mode == "sample":
            if clock:
                api += [{"source": "CLOCK", "ok": True, **probe(begin + 5 * i)} for i in range(17)]
            seconds = 90.0
        else:
            api = [{**r, "source": "ROUND", "api": r.pop("nodes"), "errors": [], "details": {}, "usage": {}, "certificates": None,
                    "clock": probe(r["started"] + begin) if clock else None}
                   for r in (api[4], api[28], api[52])]
            seconds = 30.0
        return SimpleNamespace(db=write("db", db, 100.0, "db", names.get("db_run", "run-1")),
                               api=write("api", api, seconds, mode, names.get("api_run", "run-1"),
                                         login={"loggedOut": names.get("out", True)}))

    def compare(parts):
        code = tool.main(["compare", "--site", str(site), "--out", str(out), "--db", str(parts.db[0]),
                          "--db-sha256", parts.db[1], "--api", str(parts.api[0]), "--api-sha256", parts.api[1]])
        saved = sorted(out.glob("compare-*.json"), key=lambda p: p.stat().st_mtime_ns)
        return code, json.loads(saved[-1].read_text("utf-8")) if saved else None

    return SimpleNamespace(make=make, compare=compare, site=site, out=out)


def marked(value, item):
    return {r["verdict"] for r in value["results"] if r["item"].startswith(item)}


@pytest.mark.parametrize("begin,skew,db_skew", [(7.0, 0.3, 0.0), (12.0, -0.9, 0.0), (7.0, 0.0, -0.7)])
def test_two_files_measure_the_same_cut(pair, begin, skew, db_skew):
    code, value = pair.compare(pair.make(begin=begin, skew=skew, db_skew=db_skew))
    assert code == tool.EXIT_OK, value["results"]
    (episode,) = value["episodes"]
    assert episode["seconds"] == pytest.approx(45.55, abs=0.15) and episode["backVerdict"] == tool.OK
    assert value["clocks"]["api"]["skew"] == pytest.approx(skew, abs=0.03)
    assert value["unmeasured"] == {"DB": [], "API": []}


@pytest.mark.parametrize("change", [{"skew": 1.2}, {"skew": -3.0}, {"clock": False}, {"jump": 0.8},
                                    {"skew": -0.8, "jump": 1.6}, {"skew": 0.0, "jump": 0.8}, {"skew": 0.0, "jump": -0.3},
                                    {"skew": 0.0, "jump": 0.8, "jump_end": 49.0}, {"db_jump": 0.5}])
def test_times_are_not_compared_when_the_clocks_cannot_be_trusted(pair, change):
    code, value = pair.compare(pair.make(**change))
    assert code == tool.EXIT_UNKNOWN
    assert marked(value, "두 PC의 시계") == {tool.UNKNOWN} and marked(value, "끊김") == {tool.UNKNOWN}
    assert marked(value, "상태 대조") <= {tool.UNKNOWN}
    assert all(e["verdict"] == e["backVerdict"] == tool.UNKNOWN for e in value["episodes"])


def test_other_differences_are_still_reported_without_a_clock(pair):
    records = series(total=100.0, cut=999, db_off=999, api_off=999)
    for r in records:
        r["nodes"]["nod_9"] = r["nodes"]["nod_1"]
    code, value = pair.compare(pair.make(records=records, clock=False))
    assert code == tool.EXIT_BAD and marked(value, "DB 노드 목록") == marked(value, "API 노드 목록") == {tool.BAD}


def test_a_long_cut_is_bad_in_two_files_too(pair):
    code, value = pair.compare(pair.make(records=series(total=100.0, cut=20.0, db_off=65.0, api_off=83.0)))
    assert code == tool.EXIT_BAD and value["episodes"][0]["verdict"] == tool.BAD


def test_three_rounds_are_paired_with_the_database_around_them(pair):
    steady = series(total=100.0, cut=999, db_off=999, api_off=999)
    code, value = pair.compare(pair.make(records=steady, mode="check"))
    for item in ("상태 대조", "신호 시각 대조", "두 PC의 시계"):
        assert marked(value, item) == {tool.OK}, value["results"]
    assert len(value["rounds"]) == 3 and not marked(value, "읽기")
    hole = [{**r, "ok": False, "error": "끊김"} if r["source"] == "DB" and 15 < r["ended"] < 30 else r for r in steady]
    code, value = pair.compare(pair.make(records=hole, mode="check"))
    assert marked(value, "읽기") == {tool.UNKNOWN} and code != tool.EXIT_OK
    _, value = pair.compare(pair.make(records=steady, mode="check", skew=2.0))
    assert marked(value, "상태 대조") == marked(value, "신호 시각 대조") == {tool.UNKNOWN}


def test_the_logout_of_the_other_pc_reaches_the_result(pair):
    code, value = pair.compare(pair.make(out=False))
    assert code == tool.EXIT_UNKNOWN and marked(value, "로그아웃") == {tool.UNKNOWN}


def test_changed_or_mixed_files_are_refused(pair, capsys):
    parts = pair.make()

    def refused(text, **change):
        capsys.readouterr()
        assert pair.compare(type(parts)(**{**vars(parts), **change}))[0] == tool.EXIT_REFUSED
        assert text in capsys.readouterr().out

    def again(path, data):
        import hashlib
        path.write_bytes(data)
        path.chmod(0o600)
        return path, hashlib.sha256(data).hexdigest()

    data = parts.db[0].read_bytes()
    lines = data.splitlines(keepends=True)
    refused("sha256이 적어 온 값과 다름", db=(parts.db[0], "0" * 64))
    refused("다른 쪽 파일", db=parts.api, api=parts.db)
    refused("끝까지", db=again(pair.out / "a", b"".join(lines[:-1])))
    refused("끝까지", db=again(pair.out / "b", data[:-1]))
    refused("끝까지", db=again(pair.out / "c", b"".join(lines[:5] + lines[6:])))
    refused("다른 판", db=again(pair.out / "d", data.replace(tool.tool_digest().encode(), b"0" * 64)))
    refused("--run 이름이 다름", **vars(pair.make(api_run="run-2")))
    parts.db[0].write_bytes(data.replace(b'"online"', b'"offline"', 1))
    refused("sha256이 적어 온 값과 다름")
    parts = pair.make()
    private(pair.site / "nodes.json", {"nodes": NODES, "retired": ["nod_old"]})
    refused("nodes.json이나 api.json이 지금과 다름")
    assert not list(pair.out.glob("compare-*"))


def test_results_of_another_time_are_refused(pair, capsys):
    early, late = pair.make(), pair.make(records=[
        {**r, "started": r["started"] + 300, "ended": r["ended"] + 300,
         **({"now": r["now"] + timedelta(seconds=300)} if "now" in r else {})} for r in series(total=100.0)], begin=300.0)
    assert pair.compare(type(early)(db=early.db, api=late.api))[0] == tool.EXIT_REFUSED
    assert "겹치지 않음" in capsys.readouterr().out


def test_each_side_reads_only_its_own_files(pair):
    """DB 쪽은 로그인 파일이, API 쪽은 DB 접속 문자열이 필요 없다."""
    assert tool.Site(pair.site, ()).digest
    with pytest.raises(tool.Refused, match="database.dsn"):
        tool.Site(pair.site, ("db",))
    with pytest.raises(tool.Refused) as stop:
        tool.Site(pair.site, ("api",))
    assert "database.dsn" not in str(stop.value)


@pytest.mark.parametrize("argv", [
    ["db", "--run", "a", "--seconds", "601"], ["db", "--run", "a", "--seconds", "9"],
    ["db", "--run", "../a", "--seconds", "60"], ["api", "--candidate", "c", "--run", "a b"],
    ["api", "--candidate", "c", "--run", "a", "--seconds", "241"],
    ["compare", "--db", "a", "--db-sha256", "1", "--api", "b", "--api-sha256", "2"]])
def test_limits_of_the_split_commands(argv, capsys):
    assert tool.main([*argv, "--site", "x", "--out", "y"]) == tool.EXIT_REFUSED
    assert "[실행 안 함]" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="Windows의 폴더 기준은 Windows에서만 본다")
def test_windows_folder_must_be_in_the_user_profile(tmp_path, monkeypatch):
    folder = tmp_path / "site"
    folder.mkdir()
    assert tool.private_dir(folder, "--site")
    monkeypatch.setattr(tool.Path, "home", classmethod(lambda cls: tmp_path / "other"))
    with pytest.raises(tool.Refused, match="사용자 프로필"):
        tool.private_dir(folder, "--site")
