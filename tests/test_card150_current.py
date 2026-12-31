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
        "b2ca67556bb2f4e1ab317b9c1cff35fdb2a4546941a408b65491403ae8c80540"
    )
    actual = json.loads(raw)
    assert actual["currentFieldVerification"] == "unverified"
    assert actual["fieldAcceptance"] is False
    expected = record("HEAD", 52964459186)
    expected["commit"] = "2c0edca07407a200ae1190a969c6e3379c3aae54"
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
