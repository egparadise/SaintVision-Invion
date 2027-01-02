"""A hosted instrument check never substitutes for a real LAN observation."""
import hashlib
import json
from pathlib import Path

from tools.card150_synthetic import binding, record

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/vault/30_Development/Evidence/card150-synthetic.json"


def test_latest_card150_is_the_hosted_artifact_and_matches_current_tools(monkeypatch):
    monkeypatch.chdir(ROOT)
    raw = REPORT.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "29505eb33844ff84e05ab235442fdb65d9be3ed13bdf24a839690ad088003a88"
    )
    actual = json.loads(raw)
    assert actual["currentFieldVerification"] == "unverified"
    assert actual["fieldAcceptance"] is False
    expected = record("HEAD", 53275042206)
    expected["commit"] = "0c7579ec45258d8b7a595ba7b80972d37ee0b020"
    assert actual == expected, "Repeat the hosted Card150 synthetic workflow on changed inputs"


def test_remote_recipe_stays_pinned_without_claiming_a_remote_build(monkeypatch):
    monkeypatch.chdir(ROOT)
    history = REPORT.with_name("card150-intranet-pki-lan-pilot.json")
    source = json.loads(history.read_bytes())["source"]
    recipe = "deploy/lan/Dockerfile.node.remote"
    assert binding("HEAD", recipe) == {
        "blob": source["toolGitBlobSHA1"][recipe],
        "sha256": source["toolSHA256"][recipe],
    }
