"""The installer's command on real PostgreSQL: only the owner's signed document lets one person approve."""

import json
import sys
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.ids import new_id

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools")]
import approval_mode as command  # noqa: E402
import node_overlap_authorization  # noqa: E402
import single_operator_db as single  # noqa: E402

pytestmark = pytest.mark.postgres
OPERATOR = "oidc:" + "a" * 64  # the product's own account identifier format


def spki(key):
    return command.digest(key.public_key().public_bytes(serialization.Encoding.DER,
                                                        serialization.PublicFormat.SubjectPublicKeyInfo))


def install(folder, name, key):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (name + ".pub")).write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    (folder / (name + ".spki-sha256")).write_text(spki(key), "ascii")


@pytest.fixture
def m(env, tmp_path, monkeypatch):
    """A registered operator, a passed login measurement and the owner's pinned key."""
    # Ownership of the installed trust files is the host's property; the tool's own check is unchanged.
    monkeypatch.setattr(node_overlap_authorization, "secure", lambda path: path)
    monkeypatch.setattr(command, "TRUST", tmp_path / "trust")
    monkeypatch.setenv("INV_PROVISION_DSN", env.owner)
    key, product = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    install(tmp_path / "trust/approval-mode", "owner", key)
    for duty, held in (("product", product), ("bootstrap", Ed25519PrivateKey.generate()), ("transfer", Ed25519PrivateKey.generate())):
        install(tmp_path / "trust/issuance", duty, held)
    person, user = str(uuid4()), new_id("usr")
    with psycopg.connect(env.owner, autocommit=True) as owner:
        single.tenant_scope(owner, env.tenant)
        owner.execute("""INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'synthetic')
            ON CONFLICT DO NOTHING""", (env.tenant, "t" + env.tenant[:8]))
        owner.execute("""INSERT INTO public.users(user_id,tenant_id,external_subject,email,display_name,status)
            VALUES(%s,%s,%s,%s,'synthetic','active')""", (user, env.tenant, OPERATOR, user + "@example.invalid"))
        owner.execute("INSERT INTO inv.business_subjects(tenant_id,subject_id,user_id) VALUES(%s,%s,%s)",
                      (env.tenant, OPERATOR, user))
        owner.execute("""INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve)
            VALUES(%s,%s,%s,true,true,true)""", (env.tenant, OPERATOR, person))
        owner.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,'synthetic')", (env.tenant, "b" * 64, "c" * 64))
        measurement, _ = single.measure_login(owner, env.tenant, OPERATOR)
        yield SimpleNamespace(e=env, t=env.tenant, owner=owner, key=key, product=product, person=person, user=user,
                              measurement=str(measurement), path=tmp_path)


def call(capsys, *args):
    code = command.main([str(x) for x in args])
    return code, json.loads(capsys.readouterr().out)


def refused(capsys, *args):
    code, out = call(capsys, *args)
    assert code == 2 and set(out) == {"refused"}, out
    return out["refused"]


def prepare(m, capsys, name="enable"):
    (m.path / "decision.txt").write_text("synthetic decision")
    out = m.path / (name + ".json")
    code, result = call(capsys, "prepare-enable", "--tenant", m.t, "--user-id", m.user, "--measurement", m.measurement,
                        "--receipt-spki", spki(m.product), "--decision", m.path / "decision.txt",
                        "--reason", "nobody else can approve", "--out", out)
    assert code == 0, result
    assert result["documentSha256"] == command.digest(out.read_bytes())
    return out


def signed(m, document, key=None, domain=command.DOMAIN):
    out = m.path / (uuid4().hex + ".sig")
    out.write_bytes(b64encode((key or m.key).sign(domain + document.read_bytes())))
    return out


def enabling(m, document, signature, confirm=None, tenant=None):
    return ("enable-single", "--tenant", tenant or m.t, "--document", document, "--signature", signature,
            "--confirm", confirm or command.digest(document.read_bytes()))


def mode(m):
    return m.owner.execute("SELECT approval_mode,approval_mode_version FROM inv.tenant_controls WHERE tenant_id=%s",
                           (m.t,)).fetchone()


def test_enable_restore_and_every_change_stays_visible(m, capsys):
    assert call(capsys, "status", "--tenant", m.t)[1]["mode"] == "independent-two"
    document = prepare(m, capsys)
    assert mode(m) == ("independent-two", 0)  # preparing and signing change nothing
    code, result = call(capsys, *enabling(m, document, signed(m, document)))
    assert code == 0 and result["version"] == 1, result
    row = m.owner.execute("""SELECT document,signature,operator_subject,operator_person_id::text,changed_by
        FROM inv.approval_mode_changes WHERE tenant_id=%s""", (m.t,)).fetchone()
    assert row[0] == document.read_bytes() and command.verify(row[0], row[1], m.path / "trust")
    assert row[2:4] == (OPERATOR, m.person) and row[4]
    assert refused(capsys, "restore-two", "--tenant", m.t, "--version", 0, "--reason", "stale") == "approval mode changed"
    assert call(capsys, "restore-two", "--tenant", m.t, "--version", 1, "--reason", "a second person joined") == (
        0, {"mode": "independent-two", "version": 2})
    shown = call(capsys, "status", "--tenant", m.t)[1]
    assert shown["historyIntact"] and [(x["version"], x["mode"]) for x in shown["changes"]] == [
        (1, "single-operator"), (2, "independent-two")]
    assert OPERATOR not in json.dumps(shown)
    # The signed document named version 0, so it can never switch the mode on again.
    assert refused(capsys, *enabling(m, document, signed(m, document))) == "approval mode changed"


def test_only_the_owners_exact_signed_document_is_accepted(m, capsys):
    document = prepare(m, capsys)
    good = signed(m, document)
    assert refused(capsys, *enabling(m, document, good, confirm="0" * 64)) == "CONFIRM_THE_DOCUMENT_HASH"
    assert refused(capsys, *enabling(m, document, good, tenant=str(uuid4()))) == "OTHER_TENANT"
    assert refused(capsys, *enabling(m, document, signed(m, document, m.product))) == "INVALID_SIGNATURE"
    assert refused(capsys, *enabling(m, document, signed(m, document, domain=b""))) == "INVALID_SIGNATURE"
    def change(**fields):
        doc = json.loads(document.read_bytes())
        doc.update(fields)
        path = m.path / (uuid4().hex + ".json")
        path.write_bytes(command.canonical({k: v for k, v in doc.items() if v is not None}))
        return path
    null = m.path / "null.json"
    null.write_bytes(command.canonical(dict(json.loads(document.read_bytes()), expires=None)))
    assert refused(capsys, *enabling(m, null, signed(m, null))) == "INVALID_DOCUMENT"
    altered = change(reason="other")
    assert refused(capsys, *enabling(m, altered, good)) == "INVALID_SIGNATURE"
    for bad in (change(receiptSpki=None), change(extra=1), change(purpose="other"), change(previousVersion="0"),
                change(previousVersion=True), change(reason=""), change(expires="2030-01-01T00:00:00"), change(expires=1),
                change(expires=[]), change(expires=False)):
        assert refused(capsys, *enabling(m, bad, signed(m, bad))) == "INVALID_DOCUMENT"
    spaced = m.path / "spaced.json"
    spaced.write_bytes(document.read_bytes() + b"\n")
    assert refused(capsys, *enabling(m, spaced, signed(m, spaced))) == "INVALID_DOCUMENT"
    now = datetime.now(timezone.utc)
    for expires in (now - timedelta(seconds=5), now + timedelta(hours=25)):
        late = change(expires=expires.isoformat())
        assert refused(capsys, *enabling(m, late, signed(m, late))) == "DOCUMENT_EXPIRED"
    for field, value in (("operatorPersonId", str(uuid4())), ("operatorSubject", "another"),
                         ("operatorClientId", "portal"), ("measurementResultSha256", "d" * 64),
                         ("measurementId", str(uuid4()))):
        wrong = change(**{field: value})
        assert "operator is not" in (why := refused(capsys, *enabling(m, wrong, signed(m, wrong)))) or "login measurement" in why
    other = change(receiptSpki="e" * 64)
    assert refused(capsys, *enabling(m, other, signed(m, other))) == "RECEIPT_KEY_DIFFERS"
    assert mode(m) == ("independent-two", 0)
    assert m.owner.execute("SELECT count(*) FROM inv.approval_mode_changes WHERE tenant_id=%s", (m.t,)).fetchone()[0] == 0


@pytest.mark.parametrize("duty", ["bootstrap", "transfer", "product"])
def test_a_key_with_another_duty_cannot_switch_the_mode(m, capsys, duty):
    document = prepare(m, capsys)
    install(m.path / "trust/issuance", duty, m.key)
    assert refused(capsys, *enabling(m, document, signed(m, document))) == "KEY_HAS_ANOTHER_DUTY"
    assert mode(m) == ("independent-two", 0)


@pytest.mark.parametrize("duty", ["bootstrap", "transfer", "product"])
@pytest.mark.parametrize("part", ["pub", "spki-sha256"])
def test_a_missing_or_wrong_pin_of_another_duty_refuses(m, capsys, duty, part):
    document = prepare(m, capsys)
    file = m.path / "trust/issuance" / (duty + "." + part)
    kept = file.read_bytes()
    file.unlink()
    assert refused(capsys, *enabling(m, document, signed(m, document))) == "INVALID_SIGNATURE"
    file.write_bytes(kept)
    if part == "spki-sha256":
        file.write_text("0" * 64, "ascii")
        assert refused(capsys, *enabling(m, document, signed(m, document))) == "INVALID_SIGNATURE"
    assert mode(m) == ("independent-two", 0)
    assert m.owner.execute("SELECT count(*) FROM inv.approval_mode_changes WHERE tenant_id=%s", (m.t,)).fetchone()[0] == 0


def test_two_other_duties_sharing_a_key_refuse_too(m, capsys):
    document = prepare(m, capsys)
    install(m.path / "trust/issuance", "transfer", m.product)
    assert refused(capsys, *enabling(m, document, signed(m, document))) == "KEY_HAS_ANOTHER_DUTY"


def test_only_the_installer_writes(m, capsys, monkeypatch):
    document = prepare(m, capsys)
    signature = signed(m, document)
    monkeypatch.setenv("INV_PROVISION_DSN", m.e.runtime)
    for args in (enabling(m, document, signature), ("restore-two", "--tenant", m.t, "--version", 1, "--reason", "x"),
                 ("close-admission", "--tenant", m.t, "--reason", "x"), ("close-bootstrap", "--tenant", m.t),
                 ("status", "--tenant", m.t)):
        if args[0] == "close-bootstrap":
            monkeypatch.setitem(sys.modules, "node_issuance_authority", ModuleType("node_issuance_authority"))
            sys.modules["node_issuance_authority"].close_bootstrap = lambda *a: pytest.fail("reached")
        assert refused(capsys, *args) == "INSTALLATION_OPERATOR_REQUIRED"
    monkeypatch.delenv("INV_PROVISION_DSN")
    assert refused(capsys, "status", "--tenant", m.t) == "DSN_REQUIRED"
    assert refused(capsys, "enable-single", "--tenant", m.t) == "INVALID_INPUT"


def test_an_open_mode_change_makes_the_command_give_up_quickly(m, capsys):
    document = prepare(m, capsys)
    with psycopg.connect(m.e.owner) as other:
        other.execute("SELECT 1 FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE", (m.t,))
        assert refused(capsys, *enabling(m, document, signed(m, document))) == "BUSY_TRY_AGAIN"
    assert mode(m) == ("independent-two", 0)


def test_closing_admission_is_for_the_broken_or_single_mode_only(m, capsys):
    gate = "SELECT kill_switch,version FROM inv.tenant_controls WHERE tenant_id=%s"
    before = m.owner.execute(gate, (m.t,)).fetchone()
    assert "two independent people" in refused(capsys, "close-admission", "--tenant", m.t, "--reason", "phone lost")
    document = prepare(m, capsys)
    assert call(capsys, *enabling(m, document, signed(m, document)))[0] == 0
    assert refused(capsys, "close-admission", "--tenant", m.t, "--reason", " ") == "REASON_REQUIRED"
    code, result = call(capsys, "close-admission", "--tenant", m.t, "--reason", "phone lost")
    assert code == 0 and m.owner.execute(gate, (m.t,)).fetchone() == (True, result["gateVersion"])
    assert not before[0] and call(capsys, "status", "--tenant", m.t)[1]["admissionClosed"]


def test_closing_the_first_certificate_path_runs_in_this_commands_transaction(m, capsys, monkeypatch):
    seen = []
    stub = ModuleType("node_issuance_authority")
    def close(conn, tenant, closed_by, trust):
        seen.append((conn.info.transaction_status.name, conn.execute("SELECT current_setting('inv.tenant_id')").fetchone()[0],
                     tenant, bool(closed_by), trust))
        conn.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,%s)", (tenant, "b" * 64, "f" * 64, closed_by))
    stub.close_bootstrap = close
    monkeypatch.setitem(sys.modules, "node_issuance_authority", stub)
    assert "other evidence" in refused(capsys, "close-bootstrap", "--tenant", m.t)
    assert seen == [("INTRANS", m.t, m.t, True, m.path / "trust")]


def test_signing_shows_the_document_and_never_overwrites(m, capsys, monkeypatch):
    document = prepare(m, capsys)
    stub = ModuleType("node_issuance_authority")
    stub.unlock = lambda path: m.key
    monkeypatch.setitem(sys.modules, "node_issuance_authority", stub)
    out = m.path / "enable.sig"
    args = ("sign-enable", "--document", document, "--key", m.path / "locked.pem", "--out", out)
    assert command.main([str(x) for x in args]) == 0
    assert OPERATOR in capsys.readouterr().err
    assert refused(capsys, *args) == "CHECK_CONNECTION_AND_INPUT"  # the file exists
    assert call(capsys, *enabling(m, document, out))[0] == 0


def test_the_real_closure_compares_this_database_before_it_writes(m, capsys, monkeypatch):
    import node_bootstrap_exchange as exchange

    tenant = m.e.other
    plan = dict(m.owner.execute("""SELECT json_build_object('systemIdentifier',s.system_identifier::text,
        'database',current_database(),'epoch',c.epoch::text) FROM pg_control_system() s, inv.control_epoch c
        WHERE c.singleton""").fetchone()[0])
    found = {"plan": plan}
    # The two offline copies have tests of their own; everything after them is real here.
    monkeypatch.setattr(exchange, "verify_closure", lambda trust, tenant: (found["plan"], "d" * 64))
    close = ("close-bootstrap", "--tenant", tenant)
    rows = "SELECT plan_sha256,ledger_sha256,closed_by FROM inv.bootstrap_closures WHERE tenant_id=%s"
    for change in ({"systemIdentifier": "1"}, {"database": "other"}, {"epoch": str(uuid4())}):
        found["plan"] = plan | change
        assert refused(capsys, *close)
        assert m.owner.execute(rows, (tenant,)).fetchall() == []
    found["plan"] = plan
    code, result = call(capsys, *close)
    assert code == 0 and result["planSha256"] == command.digest(command.canonical(plan))
    user = m.owner.execute("SELECT session_user").fetchone()[0]
    assert m.owner.execute(rows, (tenant,)).fetchall() == [(result["planSha256"], "d" * 64, user)]
    assert call(capsys, *close) == (0, result)  # after a lost answer the same evidence is confirmed
    found["plan"] = plan | {"extra": "changed"}
    assert "other evidence" in refused(capsys, *close)
