"""Record known vulnerabilities in what is deployed but AC-11 does not read.

    python tools/scan_deployed_dependencies.py --revision SHA --out FOLDER NAME=osv:FILE NAME=go:FILE ...

``osv`` is the JSON of ``osv-scanner --all-packages``; ``go`` is the JSON of ``govulncheck``.
This is a record, not a gate: it has no allowlist and states no pass. Whether an advisory applies
to us is judged by a person. It fails only when a target was not really read.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def read_osv(text):
    packages = [(row, source["source"]["path"]) for source in json.loads(text)["results"] for row in source["packages"]]
    if not packages:
        raise ValueError("no package was read")
    found = {}
    for row, source in packages:
        name, version = row["package"]["name"], row["package"]["version"]
        for group in row.get("groups", []):
            # A group without a score stays visible with null instead of looking harmless.
            score = float(group["max_severity"]) if group.get("max_severity") else None
            key = (row["package"]["ecosystem"], name, version, group["ids"][0])
            found[key] = {"ecosystem": key[0], "package": name, "version": version, "id": key[3],
                          "aliases": sorted(group.get("aliases", [])), "severity": score,
                          "onlyIn": sorted(row.get("dependency_groups", []))}
    return {"packages": len(packages), "findings": [found[key] for key in sorted(found)]}


def read_go(text):
    decoder, at, config, advisories, level = json.JSONDecoder(), 0, None, {}, {}
    while text[at:].strip():
        at += len(text[at:]) - len(text[at:].lstrip())
        message, at = decoder.raw_decode(text, at)
        config = message.get("config", config)
        if "osv" in message:
            advisories[message["osv"]["id"]] = message["osv"]
        if "finding" in message:
            trace = message["finding"]["trace"][0]
            rank = 2 if trace.get("function") else 1 if trace.get("package") else 0
            level[message["finding"]["osv"]] = max(rank, level.get(message["finding"]["osv"], 0))
    if not config:
        raise ValueError("no govulncheck run")
    return {"scanner": config.get("scanner_version"), "goVersion": config.get("go_version"),
            "findings": [{"id": key, "aliases": sorted(set(advisories[key].get("aliases", []))),
                          "reach": ("module", "imported", "called")[level[key]]} for key in sorted(level)]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("targets", nargs="+", metavar="NAME=osv|go:FILE")
    args = parser.parse_args(argv)
    targets, unread = {}, {}
    for value in args.targets:
        name, source = value.split("=", 1)
        kind, file = source.split(":", 1)
        if name in targets or name in unread:
            raise SystemExit(f"{name} is named twice")
        try:
            targets[name] = {"osv": read_osv, "go": read_go}[kind](Path(file).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as error:
            unread[name] = f"{type(error).__name__}: {error}"
    args.out.mkdir(parents=True, exist_ok=True)
    report = {"schemaVersion": "deployed-dependency-scan:1", "sourceHeadSha": args.revision,
              "recordOnly": True, "targets": targets, "notRead": unread}
    (args.out / "deployed-dependency-scan.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    lines = ["| Target | Findings | 9.0 and over | 7.0 to 8.9 | No score | Called by our Go code |", "|---|---|---|---|---|---|"]
    for name, row in targets.items():
        scores = [item.get("severity") for item in row["findings"]]
        called = sum(item["reach"] == "called" for item in row["findings"]) if "goVersion" in row else ""
        lines.append(f"| {name} | {len(scores)} | {sum(s is not None and s >= 9 for s in scores)} | "
                     f"{sum(s is not None and 7 <= s < 9 for s in scores)} | {scores.count(None)} | {called} |")
    lines += [f"| {name} | NOT READ: {reason} | | | | |" for name, reason in unread.items()]
    summary = "\n".join(lines) + "\n"
    (args.out / "deployed-dependency-scan.md").write_text(summary, encoding="utf-8")
    print(summary)
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
