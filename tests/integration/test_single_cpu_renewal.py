"""One real short command, signed queue, mTLS, and durable observation."""
from concurrent.futures import ThreadPoolExecutor
import time
from test_dispatch_node import approval, node_runtime, remote, prepare_queue, container
from inv.node_transport import NodeTLSClient
from lan_execution import verify_result
from fleet_cpu_events import check_continuity, PUBLIC
import pytest


@pytest.mark.postgres
def test_one_node_continuity(remote, tmp_path, monkeypatch):
    a = remote
    a.workload.update(command=["/probe", "renewal-continuity"], timeoutSeconds=30)
    prepare_queue(a)
    ticket = a.queue.acquire(a.e.tenant)
    channel = a.delivery.channels.snapshot(a.node)
    client = NodeTLSClient(**a.client_files, timeout=35)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(client.exchange, channel, ticket.envelope)
        until = time.monotonic()+12
        while time.monotonic()<until:
            active = container(a)
            if active and active["State"]["Running"]:
                break
            time.sleep(.15)
        else:
            raise ValueError("no live workload")
        physical = task.result(timeout=40)
    one = client.exchange(channel, ticket.envelope, observation_only=True)
    two = client.exchange(channel, ticket.envelope, observation_only=True)
    if not physical["receipt"] == one["receipt"] == two["receipt"]:
        raise ValueError("receipt differs")
    log = tmp_path/"report"
    monkeypatch.setenv("TRANSITION_ADMISSION_LOG", str(log))
    try:
        check_continuity(verify_result({}, ticket.envelope, two), active["Id"])
    finally:
        if log.exists():
            for line in log.read_text().splitlines():
                if PUBLIC.fullmatch(line):
                    print(line)
