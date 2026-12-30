"""The business API's response traceparent must be a usable W3C parent.

No database: the engine is never touched by the middleware or by /v1/health.
"""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from saintvision.api.app import create_app
from saintvision.config import Settings

TRACE = "1234567890abcdef1234567890abcdef"
PARENT = "00-" + TRACE + "-1234567890abcdef-01"
SHAPE = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-01")


@pytest.fixture
def client():
    app = create_app(
        engine=create_engine("sqlite://"),
        settings=Settings(database_url="unused"),
        verifier=object(),
        check_partitions_on_startup=False,
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/v1/health", "/v1/not-a-route"])
@pytest.mark.parametrize("headers", [{}, {"traceparent": PARENT}, {"traceparent": "garbage"}])
def test_parent_id_is_never_all_zero(client, path, headers):
    match = SHAPE.fullmatch(client.get(path, headers=headers).headers["traceparent"])
    assert match, "version, trace id, parent id and flags keep their published shape"
    assert int(match[2], 16), "W3C trace context: an all-zero parent-id is invalid"
    assert int(match[1], 16)


def test_trace_id_is_still_echoed_with_a_new_parent_for_every_response(client):
    seen = set()
    for _ in range(3):
        trace, span = SHAPE.fullmatch(
            client.get("/v1/health", headers={"traceparent": PARENT}).headers["traceparent"]
        ).groups()
        assert trace == TRACE and span != PARENT.split("-")[2]
        seen.add(span)
    assert len(seen) == 3


@pytest.mark.parametrize("header", ["00-" + "0" * 32 + "-1234567890abcdef-01", "00-" + TRACE + "-" + "0" * 16 + "-01"])
def test_an_all_zero_trace_or_parent_id_is_treated_as_absent(client, header):
    trace, _span = SHAPE.fullmatch(
        client.get("/v1/health", headers={"traceparent": header}).headers["traceparent"]).groups()
    assert int(trace, 16) and trace != TRACE
