"""Disposable PostgreSQL only. Withdrawals against the installed regular departure ledger and its guards."""
from datetime import datetime
import json

import psycopg
import pytest

import node_departure_receipt as receipt
import node_transition_approval as approval
import pg_withdrawal_command as fixture
from node_departure_receipt import canonical
from pg_withdrawal_command import database as guarded, site_modules  # noqa: F401
from withdrawal_departure_fixture import close_departure, departure_guard, record_departure

pytest.importorskip("install_renewal_departures", reason="needs the regular departure ledger")


@pytest.fixture(scope="module")
def database(guarded):  # noqa: F811
    from install_renewal_departures import install
    with psycopg.connect(guarded[0], autocommit=True) as db:
        departure_guard(db, enabled=True)
        install(db)
    return guarded


class Recorded(fixture.Renewed):
    """Every departure is a signed row, admitted and closed by the installed triggers."""

    def depart(self, node, version, certificate, remaining, *, closed=True, batch=None):
        self.open = record_departure(
            self.dsn, tenant=self.tenant, epoch=self.epoch, node=node, version=version, certificate=certificate,
            remaining=remaining, batch=self.batch, requester=self.requester, keys=self.keys)
        if closed and not getattr(self, "hold", False):
            self.close()

    def close(self):
        close_departure(self.dsn, self.open)
        self.departed = {**self.departed, self.node: True}


@pytest.fixture
def recorded(tmp_path, database, monkeypatch, site_modules):  # noqa: F811
    monkeypatch.setattr(approval, "TRUST", tmp_path/"trust")
    monkeypatch.setattr(approval, "secure", lambda path: path)
    monkeypatch.setattr(fixture, "stub_departures", lambda patch, current: current)
    return lambda **options: Recorded(tmp_path, *database, monkeypatch, **options)


@pytest.mark.parametrize("batches", [0, 1, 2])
def test_recorded_departure_then_withdrawal_then_second_loss(recorded, batches):
    site = recorded(withdraw=False)
    first = site.node
    live = [node for node in site.fleet.values() if node != first]
    for _ in range(batches):
        site.issue(live)
    site.run("prepare")
    site.sign()
    stored = site.run("record")
    assert site.run("record") == stored and stored["removedNodeId"] == first
    site.issue(live)
    second = site.fleet["node4"]
    site.node = second
    site.fail(second)
    (site.home/"document.json").unlink()
    site.issue([node for node in live if node != second])
    site.observed(second)
    site.run("prepare")
    site.sign()
    assert site.run("record")["generation"] == 2
    with psycopg.connect(site.dsn) as db:
        facts = receipt.read_withdrawn_devices(db, tenant=site.tenant, epoch=site.epoch)
        assert set(facts) == {first, second} and all(item["departure"] for item in facts.values())


class Early(fixture.Site):
    """The device was revoked during the installation, before its own turn."""

    def depart(self, node, version, certificate, remaining, **_):
        fixture.revoked_before_stage(self)
        progress = dict(self.journal, phase="prepared", stagedNodeIds=[])
        close_departure(self.dsn, record_departure(
            self.dsn, tenant=self.tenant, epoch=self.epoch, node=node, version=2, certificate="8"*64, batch=self.batch,
            remaining=remaining, requester=self.requester, keys=self.keys, installation=progress))

    def observe(self, name, ago, **changes):
        super().observe(name, ago, **(dict(certificate="8"*64, channelVersion=2) | changes))


def test_recorded_departure_before_installation(recorded, database, tmp_path):
    site = Early(tmp_path, *database)
    site.run("prepare")
    site.sign()
    stored = site.run("record")
    assert stored["removedNodeId"] == site.node and site.run("record") == stored


def test_open_departure_blocks_the_withdrawal_until_it_is_closed(recorded):
    site = recorded(withdraw=False)
    live = [node for node in site.fleet.values() if node != site.node]
    site.issue(live)
    site.hold, site.node = True, site.fleet["node4"]
    site.fail(site.node)
    with pytest.raises(ValueError, match="DEPARTURE_NOT_CLOSED"):
        site.run("prepare")
    assert not (site.home/"document.json").exists()
    site.close()
    site.run("prepare")
    site.sign()
    assert site.run("record")["removedNodeId"] == site.fleet["node4"]


def test_guard_refuses_another_departure_reference(recorded, monkeypatch):
    """The database also refuses a document which names other departure facts."""
    site = recorded(withdraw=False)
    import node_device_withdrawal as withdrawal
    site.run("prepare")
    raw = json.loads((site.home/"document.json").read_bytes())
    monkeypatch.setattr(withdrawal, "require_departure", lambda conn, doc: None)
    monkeypatch.setattr(withdrawal, "verify_origin", lambda *args: None)
    for changed in ({name: value for name, value in raw.items() if name != "departure"},
                    dict(raw, departure=dict(raw["departure"], archiveSha256="7"*64))):
        site.sign(canonical(changed))
        with pytest.raises(psycopg.errors.RaiseException, match="departure predecessor"):
            site.run("record")
    assert datetime.fromisoformat(raw["expires"]) > site.now
