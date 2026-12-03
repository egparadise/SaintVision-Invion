"""Compose all four original inputs and revalidate them at publication."""
from copy import deepcopy
import subprocess

import pytest

import test_s04_s08_o9_import as mixed
import test_s08_o8_record_only as captures
from tools import collect_s04_s08_operational_evidence as collector
from tools import s04_o4_window_receipt as producer


def test_o4_with_o6_o8_o9_requires_each_original(monkeypatch, tmp_path):
    name = "inv_backend_test_" + "a" * 32
    make_identity = captures._identity

    def identity(*args, **kwargs):
        return dict(make_identity(*args, **kwargs), databaseNameSha256=collector.sha256_text(name))

    monkeypatch.setattr(captures, "_identity", identity)
    database, imports = mixed._combination("o9+o6+o8")
    tenant = "00000000-0000-0000-0000-000000000001"
    start, end = "2026-09-09T07:00:00.000000+00:00", "2026-09-09T07:00:01.000000+00:00"
    original = dict(codeSha=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    producerSha256=collector.REVIEWED_O4_PRODUCER_SHA256, schema=producer.SCHEMA,
                    target="disposable_in_process", acceptanceClaim=False, tenant=tenant, route=producer.ROUTE,
                    databaseSha256=collector.sha256_text('"' + name + '"'), start=start, end=end, requests=[], ledger={})
    original["counts"], original["status"] = producer.evaluate(original)
    original["inputBindingSha256"] = collector.input_binding_sha256(original)
    imports["o4_import"] = collector.O4Import(original, name, tenant, start, end)
    evidence = collector.build_evidence(database=database, provenance=mixed.base._provenance(),
                                        source_env="INV_TEST_DATABASE_URL", **imports)
    assert evidence["observations"]["O4"]["status"] == "NOT_OBSERVED"
    assert all(evidence["observations"][key]["status"] == "RECORDED_ONLY" for key in ("O6", "O8", "O9"))
    collector.write_evidence(evidence, tmp_path, "mixed", **imports)
    for key in imports:
        with pytest.raises(ValueError):
            collector.write_evidence(evidence, tmp_path / "invalid", "missing", **{**imports, key: None})
    old = deepcopy(evidence)
    old["schemaVersion"] = collector.O9_IMPORT_VERSION
    with pytest.raises(ValueError, match="schemaVersion"):
        collector.write_evidence(old, tmp_path / "invalid", "old", **imports)
    assert not (tmp_path / "invalid").exists()
