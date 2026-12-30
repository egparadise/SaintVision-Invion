"""Report or retry a tenant's failed part publications under the runtime role."""

import argparse
import json
import os
from pathlib import Path

from inv.db import Database
from inv.object_store_config import configured_object_store, parse_object_store_configuration
from inv.part_publication import pending
from inv.snapshots import SnapshotStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--object-store", type=Path, required=True)
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args()
    db = Database(os.environ["INV_DATABASE_URL"], recovery_epoch=args.epoch)
    config = parse_object_store_configuration(json.loads(args.object_store.read_bytes()))
    store = SnapshotStore(db, configured_object_store(config))
    counts = pending(store, args.tenant, retry=args.retry)
    print(json.dumps({"remaining": sum(counts.values()), "byState": counts}, sort_keys=True))
    return 1 if counts else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("Storage attempt inventory unavailable") from None
