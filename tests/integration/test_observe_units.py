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
    assert code == tool.EXIT_OK, results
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
    assert not {"POST", "PUT", "PATCH", "DELETE"} & set(texts)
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


@pytest.mark.parametrize("seconds,every", [("9", "0.5"), ("901", "0.5"), ("60", "0.49"), ("60", "0.81"), ("60", "nan")])
def test_interval_and_duration_limits(seconds, every, capsys):
    assert tool.main(["sample", "--site", "x", "--out", "y", "--seconds", seconds, "--every", every]) == tool.EXIT_REFUSED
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
