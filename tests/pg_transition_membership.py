"""Hosted PostgreSQL lifecycle for a signed, single-use addition."""
import json

import pytest
from test_node_membership_approval import approvals, grant


def test_membership_database_replay_and_crash_recovery(grant):
    import os
    import psycopg

    dsn = os.environ["TRANSITION_FIXTURE_DSN"]
    doc, verify, _, _ = grant
    raw = json.dumps(doc).encode()
    assert verify() == doc
    with psycopg.connect(dsn, autocommit=True) as writer:
        with pytest.raises(RuntimeError, match="interrupt before claim commit"):
            with writer.transaction():
                assert approvals.claim(writer, doc, raw, resume=False) == "claimed"
                raise RuntimeError("interrupt before claim commit")
        with writer.transaction():
            assert approvals.claim(writer, doc, raw, resume=False) == "claimed"
            with psycopg.connect(dsn) as contender:
                with pytest.raises(ValueError, match="another membership writer"):
                    approvals.claim(contender, doc, raw, resume=False)
    with psycopg.connect(dsn, autocommit=True) as resumed:
        with resumed.transaction(), pytest.raises(ValueError, match="already consumed"):
            approvals.claim(resumed, doc, raw, resume=False)
        with pytest.raises(RuntimeError, match="interrupt before enrollment commit"):
            with resumed.transaction():
                assert approvals.claim(resumed, doc, raw, resume=True) == "claimed"
                approvals.advance(resumed, doc, "claimed", "enrolled")
                raise RuntimeError("interrupt before enrollment commit")
        with resumed.transaction():
            assert approvals.claim(resumed, doc, raw, resume=True) == "claimed"
            approvals.advance(resumed, doc, "claimed", "enrolled")
    with psycopg.connect(dsn, autocommit=True) as resumed:
        with resumed.transaction():
            assert approvals.claim(resumed, doc, raw, resume=True) == "enrolled"
            approvals.advance(resumed, doc, "enrolled", "handed-over")
        with resumed.transaction(), pytest.raises(ValueError, match="no matching incomplete"):
            approvals.claim(resumed, doc, raw, resume=True)
