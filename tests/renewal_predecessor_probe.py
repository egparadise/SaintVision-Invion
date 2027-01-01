"""Run the installed successor checks with archive and certificate I/O isolated."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from five_fleet_assignment import load_installed_pilot


def check(home):
    pilot = load_installed_pilot(home)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def stamp(hours):
        return (now + timedelta(hours=hours)).isoformat().replace("+00:00", "Z")

    old = dict(tenantId="tenant", recoveryEpoch=1, caBundleSHA256="ca", batchId="old",
               nextControlCertificateSHA256="cp", createdAt=stamp(-3))
    new = dict(old, schemaVersion=pilot.BATCH_ROTATION_SCHEMA, batchId="next",
               currentControlCertificateSHA256="cp", nextControlCertificateSHA256="cp2",
               createdAt=stamp(-1), overlapExpiresAt=stamp(1), certificateNotAfter=stamp(2))
    files = {name: b"fixture" for name in ("ca.pem", "node-cert.pem", "control-cert.pem",
                                           "peer-policy-overlap.json", "peer-policy-final.json")}
    previous = {n: (b"", dict(targetChannelVersion=2, nextNodeCertificateSHA256=n), files)
                for n in "abcde"}
    pilot._batch_material = lambda _: (b"", old, previous)
    pilot._batch_archive_path = lambda *_: home / "unpublished"
    pilot.worker_rotation._require_settled_archive = Mock()
    independent, held = Mock(), Mock()
    pilot.psycopg.connect = Mock(return_value=nullcontext(independent))
    cert = SimpleNamespace(public_key=lambda: SimpleNamespace(public_bytes_raw=lambda: b"key"),
                           not_valid_after_utc=now + timedelta(hours=2))
    pilot.worker_rotation._certificates = lambda _: [cert]
    pilot.worker_rotation._leaf = Mock(return_value=cert)
    pilot.worker_rotation._policy = Mock()
    pilot.x509.load_pem_x509_certificate = lambda _: cert
    pilot._validate_current_control_leaf = Mock()
    pilot.NodePrincipal = pilot.node_uri = Mock()

    def attempt(members, version=2, error=None, *, shared=False):
        connection = held if shared else independent
        connection.reset_mock()
        pilot.psycopg.connect.reset_mock()
        bundles = {n: (b"", dict(currentChannelVersion=version, currentNodeCertificateSHA256=n,
                                 nodeIP="127.0.0.1"), files) for n in members}
        try:
            pilot._finalized_predecessor(home, dict(adminDSN="", tenantId="tenant", epoch=1),
                                         dict(phase="finalized", bundlePath=str(home)),
                                         candidate=(b"", new, bundles),
                                         offline={"connection": held} if shared else None)
        except ValueError as exc:
            if not error or error not in str(exc):
                raise
        else:
            assert error is None, (members, error)

        connection.execute.assert_called_once_with("SET LOCAL lock_timeout='5s'")
        assert pilot._verify_batch_archive.call_args.args[-1] is connection
        if shared:
            pilot.psycopg.connect.assert_not_called()
            held.close.assert_not_called()
            held.commit.assert_not_called()
            held.rollback.assert_not_called()
        else:
            pilot.psycopg.connect.assert_called_once_with("")

    for kind in ("interrupted", "revoked", "finalized"):
        active = "abcde" if kind == "finalized" else "abcd"
        pilot.active_configured_nodes = lambda _: [{"nodeId": n} for n in active]
        pilot._verify_batch_archive = Mock(return_value=json.dumps({
            "schemaVersion": f"saintvision-lan-{kind}-batch:1",
            "nodeFinalizations": dict.fromkeys(active)}))
        attempt(active)
        attempt(active, shared=True)
        attempt(active, 1, "channel differs")
        for wrong in ("abc", "abce", "abcdef" if kind == "finalized" else "abcde"):
            attempt(wrong, error="differs from finalized predecessor")
        pilot._verify_batch_archive.side_effect = ValueError("invalid archive")
        attempt(active, error="invalid archive")
        attempt(active, error="invalid archive", shared=True)


if __name__ == "__main__":
    check(Path(sys.argv[1]))
