"""Exercise the assignment archive comparison using the disposable PostgreSQL database."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql

from five_fleet_assignment import database_contents


def test_assignment_snapshot_distinguishes_row_locks_from_changes():
    schema = sql.Identifier("fixture_assignment_" + uuid4().hex)
    with psycopg.connect(os.environ["TRANSITION_FIXTURE_DSN"], autocommit=True) as conn:
        with conn.transaction(force_rollback=True):
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
            table = sql.SQL("{}.jobs").format(schema)
            sequence = sql.SQL("{}.lease_seq").format(schema)
            conn.execute(sql.SQL("CREATE TABLE {} (active boolean)").format(table))
            conn.execute(sql.SQL("CREATE SEQUENCE {}").format(sequence))
            conn.execute(sql.SQL("INSERT INTO {} VALUES (true), (true)").format(table))
            original = database_contents(conn)
            conn.execute(sql.SQL("SELECT * FROM {} FOR UPDATE").format(table)).fetchall()
            assert database_contents(conn) == original
            conn.execute(sql.SQL("UPDATE {} SET active=false").format(table))
            changed = database_contents(conn)
            assert changed != original
            conn.execute("SELECT nextval(%s::regclass)", (sequence.as_string(conn),))
            assert database_contents(conn) != changed
