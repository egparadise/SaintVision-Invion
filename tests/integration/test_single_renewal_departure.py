"""One revoked channel, four surviving channels, and the PC3 document-use ledger."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import psycopg
import pytest

from test_second_departure_scope import fleet  # noqa: F401

pytestmark = pytest.mark.postgres


def approve(w, purpose, raw):
    from single_operator_db import approve_single, pass_wait

    tenant, operation = w.env.tenant, json.loads(raw)["authorization"]
    with w.c.transaction():
        request, = w.c.execute("SELECT request_id FROM inv.register_single_document(%s,%s,%s,%s)",
                               (tenant, purpose, operation, raw)).fetchone()
    with pytest.raises(psycopg.Error) as early, w.c.transaction(force_rollback=True):
        approve_single(w.c, tenant, request)
    assert early.value.sqlstate == "SA081"
    with w.c.transaction():
        pass_wait(w.c, tenant, request)
    with w.c.transaction():
        approve_single(w.c, tenant, request)


def assert_used_once(w, purpose, raw):
    import node_authority as authority

    doc = json.loads(raw)
    with w.c.transaction():
        authority.verify_document_use(w.c, doc, raw, purpose)
    with pytest.raises(psycopg.Error) as duplicate, w.c.transaction(force_rollback=True):
        authority.authorize_operation(w.c, doc, raw, None, None, purpose, None)
    assert duplicate.value.sqlstate == "SA084"


def withdraw(w, node):
    import node_withdrawal_command as command

    home = w.root / "withdraw"
    home.mkdir()
    now = datetime.now(timezone.utc)
    version, pin = w.c.execute("SELECT version,certificate_sha256 FROM inv.node_channels "
                               "WHERE tenant_id=%s AND node_id=%s", (w.env.tenant, node)).fetchone()

    def write(name, value):
        path = home / (name + ".json")
        path.write_bytes(w.canonical(value))
        return path

    flags = ["--state", w.root, "--commits", w.commits()]
    for name, minutes in (("first-probe", 90), ("second-probe", 1), ("onsite-evidence", 2)):
        row = dict(tenant=w.env.tenant, epoch=w.env.epoch, node=node, certificate=pin, channelVersion=version,
                   utc=(now - timedelta(minutes=minutes)).isoformat(), result="no-authenticated-response")
        if name == "onsite-evidence":
            row.update(result="hardware-failure", author=str(uuid4()), hostBoot="inactive-disabled",
                       physicalOrNetworkIsolationConfirmed=True,
                       stopConfirmation=dict(nodeContainer="stopped", restartPolicy="disabled",
                                             workContainers="none-running"))
        flags.extend(("--" + name, write(name, row)))

    def run(action, *extra):
        return command.run(w.pilot, command.parser().parse_args([action, *map(str, (*flags, *extra))]))

    path = home / "approval.json"
    run("prepare", "--roster", write("roster", w.slots), "--node", node, "--requester", w.requester,
        "--isolated-at", (now - timedelta(hours=3)).isoformat(), "--output", path)
    raw = path.read_bytes()
    approve(w, "node-withdrawal", raw)
    result = run("record", "--approval", path)
    assert result["removedNodeId"] == node and run("record", "--approval", path) == result
    assert_used_once(w, "node-withdrawal", raw)


@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
@pytest.mark.parametrize("installing", [False, True])
def test_single_departure_four_survivors_and_withdrawal(fleet, installing):
    from single_operator_db import change_mode, enable_single
    from node_work_preflight import before_regular_batch

    w = fleet
    removed, *live = w.ids
    w.batch(1, w.ids, "switched", w.ids)
    w.finalize(1)
    with w.c.transaction():
        version = enable_single(w.c, w.env.tenant, "fixture-operator", w.requester)
    w.batch(2, w.ids, "staging" if installing else "switched", live[:1] if installing else w.ids)
    if not installing:
        w.set_ctl(3)
    w.c.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '4 hours' "
                "WHERE tenant_id=%s AND node_id=%s", (w.env.tenant, removed))
    w.revoke(removed)
    folder = w.root / "approval"
    folder.mkdir()
    doc = w.cmd(folder, "inspect")
    assert doc["approvalMode"] == "single-operator" and doc["approvalModeVersion"] == version
    assert doc["purpose"] == (w.dep.INSTALL if installing else w.dep.SWITCHED)
    raw = w.canonical(doc)
    path = folder / "approval.json"
    path.write_bytes(raw)
    approve(w, "node-departure", raw)
    for change in (dict(removedNodeId=live[0]), dict(batchSHA256="0"*64), dict(expires=doc["issuedAt"])):
        path.write_bytes(w.canonical(dict(doc, **change)))
        with pytest.raises(ValueError):
            w.cmd(folder, "apply")
        assert w.counts()[2:] == (0, 0, 0)
    path.write_bytes(raw)
    assert not w.cmd(folder, "check")["applied"] and w.counts()[2:] == (0, 0, 0)
    # A mode change between decision and use invalidates this grant, even with
    # otherwise identical bytes. Roll back the branch to continue the same trial.
    import node_authority as authority
    with w.c.transaction(force_rollback=True):
        change_mode(w.c, w.env.tenant, "independent-two", version)
        with pytest.raises(ValueError, match="approval mode changed"):
            authority.authorize_operation(w.c, doc, raw, None, None, "node-departure", None)
    with w.c.transaction(force_rollback=True):
        journal = w.pilot._load_batch_journal(w.root)
        w.dep.authorize(w.c, w.pilot, w.root, w.state, journal, w.bundles_at[str(w.cur)],
                        folder, w.root, apply=True)
        authority.verify_document_use(w.c, doc, raw, "node-departure", current=True)
    assert w.counts()[2:] == (0, 0, 0)
    assert w.cmd(folder, "apply")["applied"]
    assert_used_once(w, "node-departure", raw)
    if installing:
        for node in live[1:]:
            w.provision(node, 3)
        w.journal("switched", live)
        w.set_ctl(3)
    w.close(folder, live)
    assert w.counts()[2:] == (1, 1, 0)
    before_regular_batch(w.state, live, pilot=w.pilot, path=w.root, revocations=w.root, leaf_seconds=7200)
    withdraw(w, removed)
    assert w.counts()[2:] == (1, 1, 1)
    before_regular_batch(w.state, live, pilot=w.pilot, path=w.root, revocations=w.root, leaf_seconds=7200)
    with w.c.transaction():
        change_mode(w.c, w.env.tenant, "independent-two", version)
    # Existing history must still verify without consuming the decision again.
    before_regular_batch(w.state, live, pilot=w.pilot, path=w.root, revocations=w.root, leaf_seconds=7200)
