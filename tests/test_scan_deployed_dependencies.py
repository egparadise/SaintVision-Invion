"""The record of deployed dependencies must not look complete when a target was not read."""
import json

from tools import scan_deployed_dependencies as scan


def osv(groups, **extra):
    package = {"package": {"name": "ws", "version": "8.21.3", "ecosystem": "npm"}, "groups": groups, **extra}
    return json.dumps({"results": [{"source": {"path": "lock"}, "packages": [package, package]}]})


def run(tmp_path, *targets):
    code = scan.main(["--revision", "a" * 40, "--out", str(tmp_path / "out"), *targets])
    return code, json.loads((tmp_path / "out/deployed-dependency-scan.json").read_text("utf-8"))


def test_every_finding_is_kept_once_with_its_score_and_its_group(tmp_path):
    (tmp_path / "a").write_text(osv([{"ids": ["GHSA-1"], "aliases": ["CVE-1"], "max_severity": "7.5"}, {"ids": ["GHSA-2"]}],
                                    dependency_groups=["dev"]), "utf-8")
    code, report = run(tmp_path, f"web=osv:{tmp_path / 'a'}")
    assert code == 0 and report["recordOnly"] is True and "verdict" not in report
    assert [(row["id"], row["severity"], row["onlyIn"]) for row in report["targets"]["web"]["findings"]] == [
        ("GHSA-1", 7.5, ["dev"]), ("GHSA-2", None, ["dev"])]


def test_go_findings_say_whether_our_code_reaches_them(tmp_path):
    messages = [{"config": {"scanner_version": "v1", "go_version": "go1.26.12"}}]
    for name, trace in {"GO-1": {"module": "m"}, "GO-2": {"module": "m", "package": "p"}, "GO-3": {"module": "m", "package": "p", "function": "f"}}.items():
        messages += [{"osv": {"id": name, "aliases": ["CVE-" + name]}}, {"finding": {"osv": name, "trace": [{"module": "m"}]}},
                     {"finding": {"osv": name, "trace": [trace]}}]
    (tmp_path / "g").write_text("\n".join(json.dumps(item, indent=1) for item in messages), "utf-8")
    code, report = run(tmp_path, f"node=go:{tmp_path / 'g'}")
    assert code == 0
    assert [(row["id"], row["reach"]) for row in report["targets"]["node"]["findings"]] == [
        ("GO-1", "module"), ("GO-2", "imported"), ("GO-3", "called")]


def test_a_target_that_was_not_read_fails_and_stays_visible(tmp_path):
    (tmp_path / "empty").write_text('{"results": []}', "utf-8")
    (tmp_path / "blank").write_text("", "utf-8")
    (tmp_path / "good").write_text(osv([]), "utf-8")
    code, report = run(tmp_path, f"a=osv:{tmp_path / 'empty'}", f"b=go:{tmp_path / 'blank'}", f"c=osv:{tmp_path / 'absent'}",
                       f"d=osv:{tmp_path / 'good'}")
    assert code == 1 and set(report["notRead"]) == {"a", "b", "c"} and set(report["targets"]) == {"d"}
