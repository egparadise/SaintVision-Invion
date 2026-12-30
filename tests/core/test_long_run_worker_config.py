"""The delivery worker holds a renewal-only key and fixed limits, or stays on protocol 1."""

import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
import pytest

from inv.sandbox import SandboxProfile
from inv.sessions import RenewalAuthority
from inv.worker import renewal_authority, validated_worker_configuration

TLS = {"ca_file": "ca", "certificate_file": "cert", "key_file": "key"}
BASE = {"tenantId": "00000000-0000-4000-8000-000000000001", "tls": TLS}
RENEWAL = {"keyFiles": ["a"], "policyVersions": ["p:1"], "profileVersions": ["f:1"]}


def configured(**extra):
    return validated_worker_configuration(json.dumps({**BASE, **extra}))


def test_without_a_renewal_section_the_worker_has_no_renewal_authority():
    assert renewal_authority(configured()) is None


@pytest.mark.parametrize("extra", [
    {"renewal": {**RENEWAL, "keyFiles": []}},
    {"renewal": {**RENEWAL, "keyFiles": ["a", "b", "c"]}},
    {"renewal": {**RENEWAL, "profileVersions": "f:1"}},
    {"renewal": {**RENEWAL, "signingKeyFile": "start-key"}},
    {"renewal": {"keyFiles": ["a"]}},
    {"lanes": {"control": 0}}, {"lanes": {"control": 33}}, {"lanes": {"control": True}}, {"lanes": {"other": 1}},
])
def test_a_wrong_setting_stops_the_worker_instead_of_being_adjusted(extra):
    with pytest.raises(ValueError, match="Exact renewal configuration|lanes out of range"):
        configured(**extra)


def test_the_first_key_starts_and_the_second_only_finishes(tmp_path):
    names = []
    for name in ("new", "old"):
        path = tmp_path / name
        path.write_bytes(Ed25519PrivateKey.generate().private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        path.chmod(0o600)
        names.append(str(path))
    config = configured(renewal={**RENEWAL, "keyFiles": names})
    authority = renewal_authority(config)
    assert len(authority.keys) == 2 and authority.key_id == next(iter(authority.keys))
    assert "PrivateKey" not in repr(authority)
    key = authority.signing_keys[0]
    for keys in ((), (key, key), [key], ("key",)):
        with pytest.raises(ValueError):
            RenewalAuthority(keys, frozenset({"p:1"}), frozenset({"f:1"}))


def test_a_renewable_profile_cannot_exceed_26_hours_and_the_default_stays_30_seconds():
    make = lambda **kwargs: SandboxProfile(  # noqa: E731
        "f:1", frozenset({"sha256:" + "a" * 64}), frozenset({"/bin/true"}), **kwargs)
    assert (make().max_timeout_seconds, make().renewable) == (30, False)
    assert make(renewable=True, max_timeout_seconds=93600).renewable
    for wrong in ({"renewable": True, "max_timeout_seconds": 93601}, {"renewable": 1}):
        with pytest.raises(ValueError):
            make(**wrong)
