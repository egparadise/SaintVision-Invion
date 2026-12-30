"""Require a passing JUnit case for every Desktop Browser fixture and journey."""
from collections import Counter
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


def check(path: Path) -> None:
    cases = ET.parse(path).findall(".//testcase")
    expected = ["test_header_browser_journey"]
    for n in range(1, 6):
        expected.extend([
            f"test_gateway_healthz_fixture_rejects_and_redacts_mismatches_without_leaking_secrets[vf-gm-{n:02}]",
            f"test_real_chromium_blocks_unexpected_healthz_against_successful_loopback_responders[vf-gm-{n:02}]",
            f"test_browser_journey_installs_shared_healthz[gm{n:02}]",
        ])
    names = Counter(case.attrib["name"] for case in cases)
    wanted = Counter(expected)
    if names != wanted:
        raise ValueError(f"GM cases missing {wanted - names}, unexpected {names - wanted}")
    for case in cases:
        if any(case.find(tag) is not None for tag in ("error", "failure", "skipped")):
            raise ValueError(f"GM case did not pass: {case.attrib['name']}")
    print(f"All {len(cases)} required GM fixture and browser cases passed")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
