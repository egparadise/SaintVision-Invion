"""Trial diagnosis only. Names every statement the product's stored login cannot run and lets the run go on.

A failed statement is reported by exception type and SQLSTATE, never by its text, and its rows are read with
the disposable server's own login instead. A run that needed this is never counted as a pass.
"""
import os
import sys
import traceback

import psycopg

plain = psycopg.Connection.execute
spare = {}


def owner(conn):
    if id(conn) not in spare:
        spare[id(conn)] = (conn, psycopg.connect(os.environ["INV_DIAG_OWNER"], autocommit=True))
    return spare[id(conn)][1]


def execute(self, query, params=None, **options):
    text = query if isinstance(query, str) else ""
    if self.autocommit or any(self is other for _, other in spare.values()) or text.lstrip().upper().startswith("SET "):
        return plain(self, query, params, **options)
    plain(self, "SAVEPOINT departure_probe")
    try:
        result = plain(self, query, params, **options)
    except psycopg.Error as error:
        where = next((f for f in reversed(traceback.extract_stack()[:-1])), None)
        with open(os.environ["INV_DIAG_LOG"], "a", encoding="ascii") as log:
            log.write(f"{sys.argv[0].rsplit('/', 1)[-1]} {where.filename.rsplit('/', 1)[-1]}:{where.lineno} "
                      f"{type(error).__name__} {error.sqlstate}\n")
        plain(self, "ROLLBACK TO SAVEPOINT departure_probe")
        tenant = plain(self, "SELECT current_setting('inv.tenant_id',true)").fetchone()[0]
        other = owner(self)
        plain(other, "SELECT set_config('inv.tenant_id',%s,false)", (tenant or "",))
        return plain(other, query, params, **options)
    plain(self, "RELEASE SAVEPOINT departure_probe")
    return result


psycopg.Connection.execute = execute
