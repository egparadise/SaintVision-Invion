"""Disposable PostgreSQL controls for renewal after operator revocation."""
from pathlib import Path

import psycopg
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from inv.ids import new_id
from inv.node_channels import provision_channel, revoke_channel
from inv.tooling import NodePrincipal
from test_regular_renewal_fence import fixture_leaf

pytestmark = pytest.mark.postgres


def test_actual_authority_rejects_both_leaves_and_accepts_survivors(env, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    from node_renewal_survivors import check_channels, revoked_identity, key_pin

    cohort = [env.node, new_id("nod"), new_id("nod")]
    specs = {}
    with psycopg.connect(env.owner) as c:
        for name in cohort:
            if name != env.node:
                c.execute("""INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
                    VALUES (%s,%s,'online',%s,0)""", (env.tenant, name, env.epoch))
            node = NodePrincipal(env.tenant, name)
            key = Ed25519PrivateKey.generate()
            old, new = [fixture_leaf(env, node, key, i) for i in (1, 2)]
            for i, leaf in enumerate((old, new)):
                provision_channel(c, node, epoch=env.epoch, endpoint="https://192.0.2.1",
                                  certificate_der=leaf.public_bytes(serialization.Encoding.DER), expected_version=i)
            pins = [leaf.fingerprint(hashes.SHA256()).hex() for leaf in (old, new)]
            specs[name] = dict(currentChannelVersion=1, targetChannelVersion=2,
                               currentNodeCertificateSHA256=pins[0], nextNodeCertificateSHA256=pins[1])
            if name == env.node:
                files = {"previous-node-cert.pem": old.public_bytes(serialization.Encoding.PEM),
                         "node-cert.pem": new.public_bytes(serialization.Encoding.PEM)}
                with pytest.raises(ValueError, match="both bound"):
                    revoked_identity(specs[name], files, {pins[1]})
                denied = revoked_identity(specs[name], files, set(pins))
                assert key_pin(fixture_leaf(env, node, key, 3).public_bytes(serialization.Encoding.PEM)) == denied
        c.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
                  (env.tenant, env.node))
        with pytest.raises(ValueError, match="remain isolated"):
            check_channels(c, env.tenant, env.epoch, specs, env.node)
        revoke_channel(c, NodePrincipal(env.tenant, env.node), expected_version=2)
        assert check_channels(c, env.tenant, env.epoch, specs, env.node)
        revoke_channel(c, NodePrincipal(env.tenant, cohort[1]), expected_version=2)
        with pytest.raises(ValueError, match="survivor unavailable"):
            check_channels(c, env.tenant, env.epoch, specs, env.node)
