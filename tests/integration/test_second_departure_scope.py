"""A second device lost after the first one was permanently withdrawn.

The real scope command, survivor authorization, withdrawal command, ledgers and guards run on
PostgreSQL. Device proofs, file ownership and the pilot file layout are the stand-ins of
test_departure_cut. The installed package runs the same command in the joined fleet journey.
"""
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from test_departure_cut import World

pytestmark = pytest.mark.postgres
SHIM = b"import second_departure_pilot as fixture\nglobals().update(vars(fixture.pilot))\n"


class Fleet(World):
    def __init__(self, *args):
        super().__init__(*args)
        self.scope = self.env.tenant + "/" + self.env.epoch
        self.slots = {"node" + str(i): n for i, n in enumerate(self.ids, 1)}
        self.pilot.peer_phase.BATCH_SCHEMA = self.phase.BATCH_SCHEMA
        self.pilot.exclusive_file = self.pilot.leaf_writer
        (self.root / "leaf-rotation-finalized").symlink_to(self.root / "arch", target_is_directory=True)
        (self.root / "ca.pem").write_bytes(b"fixture authority")
        for node in self.ids:
            self.c.execute("INSERT INTO sv_transition.renewal_layouts VALUES (%s,%s,true,repeat('b',64))",
                           (self.scope, node))
        shim = self.root / "package/tools/lan_pilot.py"
        shim.parent.mkdir(parents=True)
        (self.root / "package/deploy/lan").mkdir(parents=True)
        shim.write_bytes(SHIM)

    def batch(self, *args, **options):
        folder = super().batch(*args, **options)
        _, doc, members = self.bundles_at[str(folder)]
        doc["createdAt"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        for _, _, files in members.values():
            files["ca.pem"] = b"fixture authority"
        self.bundles_at[str(folder)] = (self.canon(doc), doc, members)
        return folder

    def lose(self, node):
        self.c.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '4 hours' "
                       "WHERE tenant_id=%s AND node_id=%s", (self.env.tenant, node))
        self.revoke(node)
        folder, _ = self.request()
        assert not self.cmd(folder, "check")["applied"]
        assert self.cmd(folder, "apply")["applied"]
        return folder

    def commits(self):
        raw, _, members = self.bundles_at[str(self.cur)]
        folder = self.root / ("commits-" + uuid4().hex)
        folder.mkdir()
        for node, value in self.dep.commit_bytes(self.pilot, self.root, folder, members, {}, installing=True).items():
            (folder / (node + ".json")).write_bytes(value)
        return folder

    def withdraw(self, node, original):
        """Prepare, sign and record through the operator command."""
        import node_requester_identity as identity
        import node_withdrawal_command as command

        home = self.root / ("withdraw-" + uuid4().hex)
        home.mkdir()
        now = datetime.now(timezone.utc)
        version, pin = self.c.execute("SELECT version,certificate_sha256 FROM inv.node_channels "
                                      "WHERE tenant_id=%s AND node_id=%s", (self.env.tenant, node)).fetchone()

        def write(name, value):
            path = home / (name + ".json")
            path.write_bytes(self.canonical(value))
            return path

        body = dict(tenant=self.env.tenant, epoch=self.env.epoch, node=node, certificate=pin, channelVersion=version,
                    result="no-authenticated-response")
        flags = ["--state", self.root, "--commits", self.commits()]
        for name, ago in (("first-probe", 90), ("second-probe", 1), ("onsite-evidence", 2)):
            row = dict(body, utc=(now - timedelta(minutes=ago)).isoformat())
            if name == "onsite-evidence":
                row.update(result="hardware-failure", author=str(uuid4()), hostBoot="inactive-disabled",
                           physicalOrNetworkIsolationConfirmed=True,
                           stopConfirmation=dict(nodeContainer="stopped", restartPolicy="disabled",
                                                 workContainers="none-running"))
            flags.extend(("--" + name, write(name, row)))

        def run(action, *extra):
            return command.run(self.pilot, command.parser().parse_args([action, *map(str, (*flags, *extra))]))

        run("prepare", "--roster", write("roster", original), "--node", node, "--requester", self.requester,
            "--isolated-at", (now - timedelta(hours=3)).isoformat(), "--output", home / "approval.json")
        raw = (home / "approval.json").read_bytes()
        purpose = json.loads(raw)["purpose"]
        signatures = write("signatures", dict(
            requester=self.people[self.requester].sign(identity.request_message(purpose, raw)).hex(),
            approvals={who: key.sign(purpose.encode() + b"\0" + raw).hex() for who, key in self.people.items()
                       if who != self.requester}))
        final = ("--approval", home / "approval.json", "--signatures", signatures)
        stored = run("record", *final)
        assert run("record", *final) == stored and stored["removedNodeId"] == node
        return stored

    def close(self, folder, live):
        """The database part of the installed retirement, in its order."""
        from node_transition_closure import record_renewed_devices, require_settled_recoveries

        journal = self.pilot._load_batch_journal(self.root)
        raw, batch, members = material = self.bundles_at[str(self.cur)]
        proofs = dict.fromkeys(live, "{}")
        with psycopg.connect(self.env.owner) as conn:
            require_settled_recoveries(conn, self.state, proofs)
            doc, sha, active, commits = self.dep.authorize(conn, self.pilot, self.root, self.state, journal, material,
                                                           folder, self.root, apply=False, persisted=True)
            assert active == set(live)
            body = dict(schemaVersion="saintvision-lan-revoked-batch:1", batchManifest=raw.decode(),
                        journalRaw=self.canon(journal).decode(),
                        terminalJournalRaw=self.canon(dict(journal, phase="finalized")).decode(),
                        nodeFinalizations=proofs, departureApprovalSHA256=sha,
                        originalCommits={n: v.decode() for n, v in commits.items()})
            data = self.canon(dict(body, controlSignature=self.signing.sign(self.canon(body)).hex()))
            self.pilot._batch_archive_path(self.root, batch).write_bytes(data)
            self.dep.close_record(conn, doc, data)
            record_renewed_devices(conn, self.state, members, proofs, pilot=self.pilot, path=self.root)
        (self.root / "journal.json").write_bytes(body["terminalJournalRaw"].encode())

    def counts(self):
        """Read on another connection, so only committed rows are counted."""
        with psycopg.connect(self.env.owner) as conn:
            return conn.execute("""SELECT
                (SELECT count(*) FROM inv.node_renewal_scopes WHERE tenant_id=%(t)s),
                (SELECT count(*) FROM public.audit_events WHERE tenant_id=%(t)s),
                (SELECT count(*) FROM inv.renewal_departures WHERE tenant=%(t)s),
                (SELECT count(*) FROM inv.renewal_departure_closures WHERE tenant=%(t)s),
                (SELECT count(*) FROM sv_transition.membership_withdrawals WHERE tenant=%(t)s)""",
                dict(t=self.env.tenant)).fetchone()

    def idle(self):
        with psycopg.connect(self.env.owner) as conn:
            for name in ("nodes", "node_channels"):
                conn.execute("SELECT 1 FROM inv." + name + " WHERE tenant_id=%s FOR UPDATE NOWAIT", (self.env.tenant,))
            assert conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                                (self.scope,)).fetchone() == (True,)

    def provision_scope(self, node, previous, *extra, departure=None):
        import provision_renewal_scope as command

        fixture = ModuleType("second_departure_pilot")
        fixture.pilot = self.pilot
        options = ["--package", self.root / "package", "--state", self.root, "--previous", previous,
                   "--node", node, "--worker", self.env.runtime_role, *extra]
        if departure:
            options.extend(("--departure", departure, "--revocations", self.root))
        output = io.StringIO()
        with pytest.MonkeyPatch.context() as patch, redirect_stdout(output):
            patch.setitem(sys.modules, "second_departure_pilot", fixture)
            patch.delitem(sys.modules, "lan_pilot", raising=False)
            patch.setattr(sys, "path", list(sys.path))
            patch.setattr(sys, "argv", ["provision_renewal_scope.py", *map(str, options)])
            patch.setenv("INV_PROVISION_DSN", self.env.owner)
            patch.setattr(command, "RESULT", sha256(SHIM).hexdigest())
            patch.setattr(command, "secure", lambda path: path)
            patch.setattr(command.os, "geteuid", lambda: 0, raising=False)
            code = command.main()
            sys.modules.pop("lan_pilot", None)
        return code, json.loads(output.getvalue())


@pytest.fixture
def fleet(postgres, env, monkeypatch, tmp_path):
    base = Path(__file__).resolve().parents[2]
    for name in ("tools", "deploy/lan"):
        monkeypatch.syspath_prepend(str(base / name))
    import install_renewal_departures as extension
    import install_transition_guards as guards
    import node_departure_receipt as receipt
    import node_requester_identity as identity
    import node_transition_approval as approval
    import node_withdrawal_command as command

    for module in (approval, receipt, identity, command):
        monkeypatch.setattr(module, "secure", lambda path: path)
    trust = tmp_path / "trust"
    monkeypatch.setattr(approval, "TRUST", trust)
    monkeypatch.setattr(receipt, "TRUST", trust)
    proof = json.dumps({"container": "1" * 64})
    fixed = ModuleType("fixed_worker_leaf_rotation")
    fixed.verify_finalized_attestation = lambda *_: {"journal": {"targetContext": {"host": proof}}}
    monkeypatch.setitem(sys.modules, "fixed_worker_leaf_rotation", fixed)
    with psycopg.connect(postgres.owner, autocommit=True) as conn:
        operator = "renewal_" + uuid4().hex
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(operator)))
        conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
            sql.Identifier(conn.info.dbname), sql.Identifier(operator)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA inv TO {}").format(sql.Identifier(operator)))
        conn.execute(sql.SQL("GRANT inv_renewal_worker TO {} WITH INHERIT FALSE").format(
            sql.Identifier(env.runtime_role)))
        guards.install(conn, operator)
        extension.install(conn)
        tenant = str(uuid4())
        conn.execute("SELECT set_config('inv.tenant_id',%s,false)", (tenant,))
        world = Fleet(conn, NS(**{**vars(env), "tenant": tenant}), tmp_path / tenant, trust, monkeypatch)
        world.canonical = receipt.canonical
        yield world


@contextmanager
def held(world, statement, values):
    with psycopg.connect(world.env.owner) as other:
        other.execute(statement, values)
        yield
        other.rollback()


@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
@pytest.mark.parametrize("order", ["switched", "installing"])
def test_scope_after_an_earlier_withdrawal(fleet, order):
    w = fleet
    first, second, *live = w.ids
    w.batch(1, w.ids, "switched", w.ids)
    w.finalize(1)
    before = w.batch(2, w.ids, "switched", w.ids)
    w.finalize(2)
    w.lose(first)
    w.withdraw(first, w.slots)
    assert w.counts()[2:] == (1, 1, 1)

    staged = [second, *live] if order == "switched" else [live[0]]
    current = w.batch(3, [second, *live], "switched" if order == "switched" else "staging", staged)
    if order == "switched":
        w.set_ctl(4)
    departure = w.lose(second)
    pending = live if order == "switched" else live[1:]
    action = "finalize" if order == "switched" else "install"

    def scope(node, *extra):
        return w.provision_scope(node, before, *extra, departure=departure)

    attempts = {}
    for node in pending:
        counts = w.counts()
        code, plan = scope(node, "--check")
        assert (code, plan.get("publication")) == (0, action), plan
        assert not plan["existing"] and not plan["blocked"] and w.counts() == counts
        w.idle()
        receipt = w.root / (node + "-scope.json")
        apply = ("--apply", "--reason", "renew", "--receipt", receipt, "--confirm")
        # Another writer stops the command without waiting and without a partial record.
        for statement, values in (
                ("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (w.scope,)),
                ("SELECT 1 FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE", (w.env.tenant,)),
                ("SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND node_id=%s FOR UPDATE", (w.env.tenant, node))):
            with held(w, statement, values):
                started = datetime.now()
                code, refused = scope(node, *apply, plan["confirm"])
                assert code == 2 and "refused" in refused
                assert datetime.now() - started < timedelta(seconds=4)
            assert w.counts() == counts and not receipt.exists()
        assert scope(node, *apply, "0" * 24) == (2, {"refused": "CHECK_AGAIN"})
        assert w.counts() == counts and not receipt.exists()
        code, result = scope(node, *apply, plan["confirm"])
        assert code == 0 and result["applied"], result
        assert w.counts() == (counts[0] + 1, counts[1] + 1, *counts[2:])
        w.idle()
        saved = receipt.read_bytes()
        attempts[node] = json.loads(saved)["attempt"]
        # The answer was lost. The old confirmation is refused, a new check returns the stored attempt.
        for lost in (False, True):
            if lost:
                receipt.unlink()
            assert scope(node, *apply, plan["confirm"]) == (2, {"refused": "CHECK_AGAIN"})
            code, again = scope(node, "--check")
            assert code == 0 and again["existing"] and again["confirm"] != plan["confirm"]
            code, replay = scope(node, *apply, again["confirm"])
            assert code == 0 and not replay["applied"] and receipt.read_bytes() == saved
        assert w.counts() == (counts[0] + 1, counts[1] + 1, *counts[2:])
    code, refused = scope(second, "--check")
    assert code == 2 and refused == {"refused": "REVOKED_TARGET"}
    stored = w.c.execute("SELECT node_id,attempt_id::text FROM inv.node_renewal_scopes WHERE tenant_id=%s "
                         "AND publication=%s", (w.env.tenant, action)).fetchall()
    assert dict(stored) == attempts

    if order == "installing":
        for node in pending:
            w.provision(node, 4)
        w.journal("switched", live)
        w.set_ctl(4)
        for node in live:
            code, plan = scope(node, "--check")
            assert (code, plan.get("publication")) == (0, "finalize"), plan
            code, result = scope(node, "--apply", "--reason", "renew", "--receipt",
                                 w.root / (node + "-final.json"), "--confirm", plan["confirm"])
            assert code == 0 and result["applied"], result
    w.close(departure, live)
    assert w.counts()[2:] == (2, 2, 1)

    from node_work_preflight import before_regular_batch

    def admitted():
        before_regular_batch(w.state, live, pilot=w.pilot, path=w.root, revocations=w.root, leaf_seconds=7200)

    admitted()
    stored = w.withdraw(second, {slot: node for slot, node in w.slots.items() if node != first})
    assert stored["generation"] == 2 and w.counts()[2:] == (2, 2, 2)
    admitted()

    # The next regular renewal carries no departure and keeps its own connection mode.
    w.batch(4, live, "prepared", [])
    code, plan = w.provision_scope(live[0], current, "--check")
    assert (code, plan.get("publication")) == (0, "install"), plan
    code, result = w.provision_scope(live[0], current, "--apply", "--reason", "renew", "--receipt",
                                     w.root / "next.json", "--confirm", plan["confirm"])
    assert code == 0 and result["applied"], result
