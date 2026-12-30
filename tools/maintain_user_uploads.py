"""Run regularly for each tenant, including when there are no active uploads."""

import argparse
import json
import os
from pathlib import Path

from inv.control import Control
from inv.db import Database
from inv.object_store import ObjectStoreRegistry
from inv.object_store_config import configured_object_store, parse_object_store_configuration
from inv.user_upload_maintenance import run_scheduled
from inv.user_uploads import Uploads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--object-store", type=Path, required=True)
    args = parser.parse_args()
    db = Database(os.environ["INV_DATABASE_URL"], recovery_epoch=args.epoch)
    provider = configured_object_store(
        parse_object_store_configuration(json.loads(args.object_store.read_bytes()))
    )
    counts = run_scheduled(Uploads(Control(db), provider, ObjectStoreRegistry([provider])), args.tenant)
    print(json.dumps(counts, sort_keys=True))
    return int(any(counts.values()))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("User file maintenance unavailable") from None
