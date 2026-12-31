"""Register or recheck the fixed local synthetic model from the PC3 API container."""

import argparse
import json
import os
import sys

from inv.business_surface import configured_business
from inv.db import Database
from inv.errors import DomainError
from inv.identity import AccessTokens, strict_object, trusted_file
from inv.model_import import ImportIncomplete, ModelImport
from inv.model_registry_config import configured_model_roots
from inv.model_replica import SignedModelVerifier
from inv.node_transport import NodeTLSClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "project", "model", "version", "key"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--check", action="store_true", help="Verify an existing registration without writing")
    args = parser.parse_args()
    settings = strict_object(trusted_file(args.config))
    tokens = AccessTokens(**settings["identity"])
    identity = tokens.verify(sys.stdin.readline(32769).strip())
    db = Database(os.environ["INV_RUNTIME_DSN"], recovery_epoch=os.environ["INV_RECOVERY_EPOCH"])
    verifier = SignedModelVerifier(
        NodeTLSClient(**settings["workspace"]["tls"]),
        **configured_model_roots(settings["modelVerifier"]),
    )
    engine = configured_business(db, tokens).state.denial_engine
    try:
        registration = ModelImport(db, engine, verifier, identity, args.project,
                                   args.model, args.version, args.key)
        print(json.dumps(registration.run(check=args.check), sort_keys=True))
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except ImportIncomplete as error:
        print(json.dumps({"error": error.code, "reason": error.detail, **error.recovery}), file=sys.stderr)
        sys.exit(1)
    except DomainError as error:
        print(json.dumps({"error": error.code, "reason": error.detail}), file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        # Paths, connection strings, keys and raw transport errors stay private.
        print(json.dumps({"error": type(error).__name__, "reason": "Registration unconfirmed"}),
              file=sys.stderr)
        sys.exit(1)
