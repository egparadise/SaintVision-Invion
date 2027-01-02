"""How long the preparation written in NB-138 takes at several sizes. Runner times, never field estimates."""
import os
import re
import subprocess
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from common import BLOCKS, note
from terminal import where

ROWS = 1_000_000  # about 1.1 GB with its key


def main():
    assert os.environ["GITHUB_ACTIONS"] == "true"
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    text = BLOCKS["NB-138"]["text"]
    shared = text[text.index("sql() {"):text.index("sure '")]
    other = BLOCKS["NB-131"]["text"]
    assert shared in other  # both blocks prepare in exactly the same way
    parts = conninfo_to_dict(admin)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("CREATE DATABASE sized")
    env = dict(PATH=os.environ["PATH"], PGHOST=parts["host"], PGPORT=parts["port"], PGUSER=parts["user"], PGPASSWORD=parts["password"], PGDATABASE="sized")
    dsn, filled = make_conninfo(admin, dbname="sized"), 0
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("CREATE TABLE filler(n bigint PRIMARY KEY, pad text)")
    for gigabytes in (0, 1, 4):
        with psycopg.connect(dsn, autocommit=True) as c:
            for filled in range(filled, gigabytes):
                c.execute("INSERT INTO filler SELECT g, repeat(md5(g::text), 33) FROM generate_series(%s::bigint, %s::bigint) g", (filled * ROWS + 1, (filled + 1) * ROWS))
            filled = gigabytes
            size, = c.execute("SELECT pg_database_size('sized')").fetchone()
        for state in ("as written", "again"):
            began = time.monotonic()
            got = subprocess.run(["bash", "-c", "set -euo pipefail\n" + shared + "settle"], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
            line = re.search(r"DB_SETTLED.*", got.stdout)
            assert got.returncode == 0 and line, got.stderr[-300:].replace(parts["password"], "<>")
            note("MEASURED", size, "bytes", state, round(time.monotonic() - began, 1), "s", "waited" if "기다립니다" in got.stdout else "no wait")
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.execute("SHOW autovacuum").fetchone() == ("on",)
        assert c.execute("SELECT count(*) FROM pg_stat_all_tables WHERE relname='filler' AND last_analyze IS NOT NULL AND n_mod_since_analyze=0").fetchone() == (1,)
        assert c.execute("SELECT max(age(relfrozenxid)) < 1000 FROM pg_class WHERE relname IN ('filler','pg_statistic')").fetchone() == (True,)
    note("settle PASS")


if __name__ == "__main__":
    with where():
        main()
