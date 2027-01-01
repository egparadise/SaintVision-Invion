"""Exercise the documentation with real configuration readers and disposable keys."""
import json
import sys

import pytest
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from inv.identity import AccessTokens
from inv.single_approval import configure
from inv.workspace_config import configured_workspace
from jwt_support import jwt_fixture
from pki_support import authority, credentials, issue
from tools.prepare_server_config import collect


def test_configured_server_example(tmp_path):
    doc = Path("deploy/CONFIGURED-SERVER.md").read_text(encoding="utf-8")
    raw = doc.split("```json\n", 1)[1].split("\n```", 1)[0]
    (tmp_path / "api.json").write_text(raw, encoding="utf-8")
    identity = json.loads(raw)["identity"]
    assert identity["audience"] == "sv-api" and identity["client_ids"] == ["sv-portal"]
    jwt_fixture(tmp_path, identity["tenant_id"], issuer=identity["issuer"])
    ca = authority()
    credentials(tmp_path, ca, issue(ca, "urn:example:control"), prefix="control")
    for name, data in (("ca.pem", ca.pem), ("node-mtls-ca.pem", ca.pem),
                       ("object-store.json", b'{"accessKeyId":"example","secretAccessKey":"example"}')):
        (tmp_path / name).write_bytes(data)
    for name in ("product-receipt.pem", "signer-key.pem"):
        (tmp_path / name).write_bytes(Ed25519PrivateKey.generate().private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    for p in tmp_path.iterdir():
        p.chmod(0o600)
    files, private, _, _ = collect(tmp_path)
    assert {"product-receipt.pem", "signer-key.pem", "control-key.pem", "object-store.json"} <= private
    # Only relocate the container mounts. Keep the same JSON fields and values.
    config = json.loads(files["api.json"].decode().replace("/run/saintvision/", tmp_path.as_posix() + "/")
                        .replace("/var/lib/saintvision/", tmp_path.as_posix() + "/"))
    assert config["business"] is True
    auth = AccessTokens(**config["identity"])
    db = SimpleNamespace()
    configure(db, config["approvalLogin"], config["allowedOrigins"])
    assert db.receipt_key
    if sys.platform != "linux":
        from inv.errors import DomainError
        with pytest.raises(DomainError, match="Workspace handle provider requires Linux"):
            configured_workspace(db, auth.tenant_id, config["workspace"])
        return
    for name in ("working", "objects", "restore"):
        (tmp_path / name).mkdir(mode=0o700)
    workspace = configured_workspace(db, auth.tenant_id, config["workspace"])
    assert workspace.runtime.profile.allow_terminal and workspace.recovery is not None
