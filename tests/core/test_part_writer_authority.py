"""Closed policy and bucket inventory required before any failed PUT can be removed."""

import json

import pytest

from tools import attest_part_writer as audit


@pytest.mark.parametrize("case", ["approved", "enabled", "suspended", "other-writer", "anonymous",
                                  "extra-action", "ldap", "access-key", "missing-state"])
def test_inventory(case, monkeypatch):
    for key, value in {"INV_OBJECT_STORE_BUCKET": "saintvision-objects",
                       "INV_OBJECT_STORE_PREFIX": "saintvision/product",
                       "INV_OBJECT_STORE_ACCESS_KEY_ID": "writer",
                       "MINIO_ROOT_USER": "admin",
                       "INV_OBJECT_STORE_ENDPOINT": "http://127.0.0.1:9000"}.items():
        monkeypatch.setenv(key, value)

    def inventory(*args):
        if args[:3] == ("admin", "user", "list"):
            users = [{"accessKey": "writer", "userStatus": "enabled", "policyName": "saintvision-product"}]
            if case == "other-writer":
                users.append(dict(users[0], accessKey="second"))
            return users
        if args[1] == "group":
            return [{"status": "success"}]
        if args[1] == "accesskey":
            return [{"user": u, "stsKeys": None, "svcaccs": ["extra"] if case == "access-key" else None}
                    for u in ("writer", "admin")]
        if args[1] == "config":
            address = "server_addr" if args[-1] == "identity_ldap" else "config_url"
            return [{"config": [{"subSystem": args[-1], "kv": [{"key": address, "value":
                "configured" if case == "ldap" and address == "server_addr" else ""}]}]}]
        if args[0] == "anonymous":
            return [{"permission": "public" if case == "anonymous" else "private"}]
        if args[0] == "version":
            return [{"versioning": {} if case == "missing-state" else
                     {"status": case.title() if case in {"enabled", "suspended"} else "", "MFADelete": ""}}]
        if args[2] == "entities":
            return [{"result": {"policyMappings": [{"policy": "saintvision-product",
                                                    "users": ["writer"], "groups": None}]}}]
        assert args[2] == "info"
        policy = json.loads((audit.POLICIES / "product-policy.json").read_bytes())
        if case == "extra-action":
            policy["Statement"][0]["Action"].append("s3:*")
        return [{"policyInfo": {"Policy": policy}}]

    monkeypatch.setattr(audit, "mc", inventory)
    if case == "approved":
        assert audit.audit()["exclusive"]
    else:
        with pytest.raises(ValueError):
            audit.audit()


def test_refresh_preserves_previous_until_atomic_install_and_revokes_on_error(tmp_path, monkeypatch):
    path = tmp_path / "proof"
    path.write_bytes(b"old")

    def check():
        assert path.read_bytes() == b"old"
        return {"generation": 2}

    monkeypatch.setattr(audit, "audit", check)
    monkeypatch.setattr(audit.os, "fchmod", lambda *_: None, raising=False)
    audit.refresh(path)
    assert json.loads(path.read_bytes()) == {"generation": 2}

    def failed():
        assert path.exists()
        raise ValueError("audit failed")

    monkeypatch.setattr(audit, "audit", failed)
    with pytest.raises(ValueError):
        audit.refresh(path)
    assert not list(tmp_path.iterdir())
