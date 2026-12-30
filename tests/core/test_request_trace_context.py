"""The request's trace id reaches the database layer and never leaks between requests."""

import asyncio

import pytest
from starlette.concurrency import run_in_threadpool

from inv.app import Boundary
from inv.tracing import bound_trace, current_trace_id

TRACE = "1234567890abcdef1234567890abcdef"


def serve(app, headers=()):
    sent = []
    scope = {"type": "http", "method": "GET", "path": "/v1/x", "headers": list(headers)}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def main():
        await Boundary(app, [])(scope, receive, send)
        return current_trace_id()

    return asyncio.run(main()), sent


def test_worker_threads_see_the_request_trace_and_it_is_cleared_afterwards():
    seen = []

    async def app(scope, receive, send):
        seen.append(await run_in_threadpool(current_trace_id))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    after, sent = serve(app, [(b"traceparent", f"00-{TRACE}-1234567890abcdef-01".encode())])
    assert seen == [TRACE] and after == ""
    assert TRACE.encode() in dict(sent[0]["headers"])[b"traceparent"]


def test_a_failing_request_still_clears_its_trace():
    async def app(scope, receive, send):
        assert current_trace_id()
        raise RuntimeError("synthetic")

    try:
        after, _sent = serve(app)
    except RuntimeError:
        after = current_trace_id()
    assert after == ""


def test_concurrent_requests_do_not_share_a_trace():
    async def one(value):
        with bound_trace(value):
            await asyncio.sleep(0)
            return current_trace_id()

    async def main():
        return await asyncio.gather(*(one(f"{n:032x}") for n in range(1, 30)))

    assert asyncio.run(main()) == [f"{n:032x}" for n in range(1, 30)]


def test_background_work_has_no_trace():
    assert current_trace_id() == ""
    with pytest.raises(ValueError):
        with bound_trace(TRACE):
            raise ValueError
    assert current_trace_id() == ""
