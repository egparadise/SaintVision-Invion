"""The sv_transition definer profile matches the pinned node SQL and fails closed.

Offline half: the profile is compared with the exact SQL bytes the installer pins, and the
evaluator is driven with synthetic catalogue rows. The PostgreSQL half is
``tests/pg_transition_definer_profile.py``.
"""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "deploy/lan/transition"
sys.path.insert(0, str(ROOT / "tools"))
SPEC = importlib.util.spec_from_file_location(
    "transition_definer_profile", ROOT / "tools/check_transition_definer_profile.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
PROFILE = tool.load_profile()
READER = PROFILE["functionOwners"]["registrationReader"]["role"]
DBA = "fixture_dba"
OPERATOR = "fixture_operator"
DATABASE_OID = 16384
FUNCTION_RE = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+([\w.]+)\s*\(([^)]*)\)(.*?)\bAS\s+\$\w*\$", re.I | re.S
)
INSTALLER = " ".join((ROOT / "tools/install_transition_guards.py").read_text(encoding="utf-8").split())


def sql_text(name):
    return (SQL / name).read_bytes().decode("utf-8-sig")


def pinned_files():
    return [name for name in PROFILE["source"]["sqlSHA256"]]


def declared_functions():
    found = {}
    for name in pinned_files():
        for match in FUNCTION_RE.finditer(sql_text(name)):
            args = ", ".join(a.split()[-1].removeprefix("pg_catalog.") for a in match.group(2).split(",") if a.strip())
            header = " ".join(match.group(3).split())
            config = re.search(r"SET search_path\s*=\s*(\w+(?:\s*,\s*\w+)*)", header)
            path = ", ".join(part.strip() for part in config.group(1).split(",")) if config else None
            found[f"{match.group(1)}({args})"] = {
                "definer": "SECURITY DEFINER" in header.upper(),
                "config": [f"search_path={path}"] if config else [],
                "file": name,
            }
    return found


def test_profile_binds_the_installer_pins_and_the_committed_bytes():
    import install_transition_guards as installer

    import install_renewal_departures as extension

    assert extension.SOURCE == SQL / "0090_renewal_departures.sql"
    assert extension.SOURCE.name not in installer.PINS
    pins = {**installer.PINS, extension.SOURCE.name: extension.PIN}
    assert PROFILE["source"]["sqlSHA256"] == pins
    for name, digest in pins.items():
        assert hashlib.sha256((SQL / name).read_bytes()).hexdigest() == digest, name


def test_profile_lists_exactly_the_declared_definers_with_their_search_path():
    declared = declared_functions()
    definers = {sig for sig, spec in declared.items() if spec["definer"]}
    assert definers == set(PROFILE["functions"]) and len(definers) == 20
    for signature, spec in PROFILE["functions"].items():
        assert spec["config"] == declared[signature]["config"], signature
        assert spec["config"] == ["search_path=pg_catalog, pg_temp"], signature
        assert spec["definerReason"].strip()
    for signature, spec in PROFILE["callees"].items():
        assert declared[signature]["definer"] is False
        assert spec["config"] == declared[signature]["config"] == ["search_path=pg_catalog, pg_temp"]
    # Helpers outside the profile run inside the definers as well.
    assert {s: d["config"] for s, d in declared.items() if d["config"] != ["search_path=pg_catalog, pg_temp"]} == {}


def owned_by(key):
    return [s for s, c in [*PROFILE["functions"].items(), *PROFILE["callees"].items()] if c["owner"] == key]


def test_profile_owner_and_grants_match_the_privilege_sql():
    text = " ".join(sql_text("resume_guard_privileges.sql").split())
    for signature in owned_by("registrationReader"):
        name, args = signature[:-1].split("(")
        compact = args.replace(" ", "")
        assert f"ALTER FUNCTION {name}({compact}) OWNER TO {READER};" in text, signature
    owned = [*PROFILE["functions"], *owned_by("registrationReader")]
    revoked = " ".join(sql_text(n) for n in pinned_files())
    revoked = " ".join(revoked.split()).replace(", ", ",")
    for signature in owned:
        name = signature.split("(")[0]
        assert re.search(r"REVOKE ALL ON FUNCTION [^;]*" + re.escape(name) + r"\(", revoked), signature
        # Everyone else is granted by the installer; the SQL itself names only the grantees written out in the profile.
        grants = re.findall(r"GRANT EXECUTE ON FUNCTION ([^;]*" + re.escape(name) + r"\([^;]*) TO ([^;]*);", revoked)
        fixed = [e["grantee"] for e in PROFILE["functions"].get(signature, {"acl": []})["acl"] if e["grantee"][0] != "@"]
        assert grants == [(signature.replace(", ", ","), grantee) for grantee in fixed], signature
    assert f"GRANT EXECUTE ON FUNCTION sv_transition.resume_device_lock(uuid,text) TO {READER};" in revoked
    (target,) = owned_by("foundingTargetReader")
    assert PROFILE["functionOwners"]["foundingTargetReader"]["allowedWrites"] == []
    assert [e["grantee"] for e in PROFILE["functions"][target]["acl"]] == ["@owner", "inv_kernel"]
    assert f"ALTER FUNCTION {target.replace(', ', ',')} OWNER TO sv_founding_target_reader;" in revoked


def test_installer_owners_operator_grants_and_owner_writes_match_the_profile():
    import install_transition_guards as installer

    owners = PROFILE["functionOwners"]
    assert owners["withdrawalGuard"]["role"] == installer.WITHDRAWAL_OWNER
    assert owners["killProof"]["roleTemplate"] == "sv_kill_proof_{databaseOid}"
    assert 'sql.Identifier(f"sv_kill_proof_{oid}")' in INSTALLER
    loop = re.search(r'for function in \(("[^)]*\)",?\s*)+\):', INSTALLER)
    installed = set(re.findall(r'"([\w]+\([^)]*\))"', loop.group(0)))
    assert {"sv_transition." + f for f in installed} == {
        s.replace(", ", ",") for s in owned_by("withdrawalGuard")}
    assert ("ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) OWNER TO {}" in INSTALLER
            and owned_by("killProof") == ["sv_transition.approved_kill(uuid, uuid)"])
    # The operator (the installer's ledger owner login) executes exactly these two routines.
    granted = set(re.findall(r"GRANT EXECUTE ON FUNCTION (sv_transition\.\w+\([^)]*\)) TO \{\}", INSTALLER))
    uses = {s.replace(", ", ",") for s, c in PROFILE["functions"].items() if tool._uses_operator(c)}
    assert granted == uses == {"sv_transition.approved_kill(uuid,uuid)", "sv_transition.withdrawal_now()"}
    for grant in ("GRANT UPDATE(offered) ON inv.resources TO {}",
                  "GRANT UPDATE(used_by) ON sv_transition.withdrawal_releases TO {}",
                  "GRANT SELECT,UPDATE ON SEQUENCE sv_transition.withdrawal_clock_us TO {}",
                  "GRANT SELECT(tenant_id,node_id,enabled),UPDATE(enabled) ON inv.project_nodes TO {}",
                  "GRANT UPDATE(updated_at) ON inv.tenant_controls TO {}"):
        assert grant in INSTALLER, grant
    assert owners["withdrawalGuard"]["allowedWrites"] == [
        "inv.project_nodes(enabled):UPDATE", "inv.resources(offered):UPDATE", "sv_transition.withdrawal_clock_us:UPDATE",
        "sv_transition.withdrawal_releases(used_by):UPDATE"]
    assert owners["killProof"]["allowedWrites"] == ["inv.tenant_controls(updated_at):UPDATE"]
    assert owners["registrationReader"]["allowedWrites"] == []


def test_overlap_routines_and_recovery_role_match_the_installer():
    role = PROFILE["accessRoles"]["overlapOperator"]
    assert role["roleTemplate"] == "sv_overlap_operator_{databaseOid}"
    assert 'sql.Identifier("sv_overlap_operator_" + str(db_oid))' in INSTALLER
    assert ('"CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE " '
            '"NOREPLICATION NOBYPASSRLS").format(recovery)') in INSTALLER
    assert role["attributes"] == {
        "rolcanlogin": True, "rolsuper": False, "rolinherit": False, "rolcreaterole": False,
        "rolcreatedb": False, "rolreplication": False, "rolbypassrls": False}
    from install_transition_guards import OVERLAP_OPERATOR, OVERLAP_ROUTINES

    assert 'grant_rights(conn, "sv_overlap_operator_" + str(db_oid), OVERLAP_OPERATOR)' in INSTALLER
    writes = [r for r in OVERLAP_OPERATOR if re.search("INSERT|UPDATE|DELETE|TRUNCATE|CREATE", r)]
    assert writes == ["SELECT,INSERT,UPDATE(archive_sha,superseded_by) ON sv_transition.overlap_attempts"]
    assert role["allowedWrites"] == [
        "sv_transition.overlap_attempts(archive_sha):UPDATE",
        "sv_transition.overlap_attempts(superseded_by):UPDATE", "sv_transition.overlap_attempts:INSERT"]
    uses = {s for s, c in PROFILE["functions"].items()
            if any(e["grantee"] == "@role:overlapOperator" for e in c["acl"])}
    import install_renewal_departures as extension

    reader = "sv_transition.renewal_departure_read(uuid, uuid, text)"
    assert extension.READ == reader.replace(", ", ",")
    source = (ROOT / "tools/install_renewal_departures.py").read_text(encoding="utf-8")
    assert 'grant(conn, "sv_overlap_operator_" + oid, ("EXECUTE ON FUNCTION " + READ,))' in source
    assert uses == {reader, "sv_transition.overlap_now()", "sv_transition.overlap_lock_fleet(uuid, uuid)",
                    "sv_transition.overlap_require_idle(uuid, uuid, text)"}
    assert ("EXECUTE ON FUNCTION sv_transition.overlap_now(),sv_transition.overlap_lock_fleet(uuid,uuid),"
            "sv_transition.overlap_require_idle(uuid,uuid,text)") \
        in OVERLAP_OPERATOR
    # No definer runs as the trusted installer: each overlap routine has its own private owner.
    assert not [s for s, c in PROFILE["functions"].items() if c["owner"] == "@schemaOwner"]
    assert {"sv_transition." + signature.replace(",", ", "): f"sv_overlap_{name}_{{databaseOid}}"
            for signature, name in OVERLAP_ROUTINES} == {
        s: PROFILE["functionOwners"][PROFILE["functions"][s]["owner"]]["roleTemplate"]
        for s in (uses - {reader}) | {"sv_transition.overlap_attempt_fence()"}}
    for signature, key, role in ((reader, "departureReader", "departure"),
                                 (extension.GUARD, "departureGuard", "departure_guard")):
        spec = PROFILE["functions"][signature]
        assert spec["owner"] == key
        assert PROFILE["functionOwners"][key]["roleTemplate"] == f"sv_overlap_{role}_{{databaseOid}}"
        expected = ["@owner"] + (["@role:overlapOperator"] if signature == reader else [])
        assert spec["acl"] == [{"grantee": who, "grantor": "@owner", "privilege": "EXECUTE", "grantable": False}
                               for who in expected]


def test_overlap_owners_match_the_installer():
    block = INSTALLER.split("def install_overlap_owners(", 1)[1].split("def install(", 1)[0]
    assert ('"CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "' in block
            and '"NOREPLICATION NOBYPASSRLS").format(sql.Identifier(role))' in block)
    assert 'role = f"sv_overlap_{name}_{db_oid}"' in block
    from install_transition_guards import OVERLAP_OWNERS

    granted = {name: grants for name, _, grants in OVERLAP_OWNERS}
    expected = {
        "Clock": ("sv_transition.overlap_now()", ["sv_transition.overlap_clock_us:UPDATE"],
                  ["SELECT,UPDATE ON SEQUENCE sv_transition.overlap_clock_us"]),
        "Fence": ("sv_transition.overlap_attempt_fence()",
                  ["sv_transition.overlap_attempts(attempt_id):UPDATE",
                   "sv_transition.overlap_withdrawal_closures:INSERT",
                   "inv.tenant_controls(updated_at):UPDATE",
                   "inv.node_channels(lock_sentinel):UPDATE"],
                  ["SELECT,UPDATE(attempt_id) ON sv_transition.overlap_attempts",
                   "SELECT,INSERT ON sv_transition.overlap_withdrawal_closures",
                   "SELECT(tenant_id,kill_switch),UPDATE(updated_at) ON inv.tenant_controls",
                   "certificate_sha256),UPDATE(lock_sentinel) ON inv.node_channels"]),
        "Fleet": ("sv_transition.overlap_lock_fleet(uuid, uuid)",
                  ["inv.control_epoch(singleton):UPDATE", "inv.tenant_controls(tenant_id):UPDATE",
                   "inv.nodes(node_id):UPDATE", "inv.node_channels(lock_sentinel):UPDATE"],
                  ["SELECT(singleton,epoch),UPDATE(singleton) ON inv.control_epoch",
                   "SELECT(tenant_id),UPDATE(tenant_id) ON inv.tenant_controls",
                   "SELECT(tenant_id,node_id,status,recovery_epoch),UPDATE(node_id) ON inv.nodes",
                   "UPDATE(lock_sentinel) ON inv.node_channels"]),
    }
    for name, (function, writes, grants) in expected.items():
        owner = PROFILE["functionOwners"]["overlap" + name]
        assert owner["roleTemplate"] == f"sv_overlap_{name.lower()}_{{databaseOid}}"
        assert not any(owner["attributes"].values()) and len(owner["attributes"]) == 7
        assert owner["allowedWrites"] == writes
        assert [s for s, c in PROFILE["functions"].items() if c["owner"] == "overlap" + name] == [
            function, *(["sv_transition.overlap_require_idle(uuid, uuid, text)"] if name == "Fleet" else [])]
        for grant in grants:
            assert any(grant in right for right in granted[name.lower()]), grant
    # Every write grant of the installer is one of those listed above.
    rights = " ".join(right for grants in granted.values() for right in grants)
    assert len(re.findall(r"\b(?:INSERT|UPDATE|DELETE|TRUNCATE|REFERENCES|TRIGGER|ALL)(?=\(|,| ON )", rights)) == 9


def test_the_recovery_role_is_checked_like_an_owner():
    full, seen, profile = world()
    where = "<transition access role overlapOperator>"
    seen["owners"]["overlapOperator"]["writes"].append("inv.node_channels:UPDATE")
    assert problems(full, seen, profile) == {where: ["transition_owner_can_write"]}
    full, seen, profile = world()
    seen["owners"]["overlapOperator"]["rolbypassrls"] = True
    assert problems(full, seen, profile) == {where: ["transition_owner_attributes_differ"]}
    full, seen, profile = world()
    seen["owners"]["overlapOperator"] = None
    assert problems(full, seen, profile) == {where: ["transition_owner_role_missing"]}


def test_an_unknown_access_role_is_refused_at_load(tmp_path):
    value = copy.deepcopy(PROFILE)
    del value["accessRoles"]
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError, match="access role is unknown"):
        tool.load_profile(path)


def test_trigger_bindings_match_the_sql():
    expected = set()
    for name in pinned_files():
        text = " ".join(sql_text(name).split())
        for trigger, timing, events, columns, relation, level, function in re.findall(
            r"CREATE (?:OR REPLACE |CONSTRAINT )?TRIGGER (\w+) (BEFORE|AFTER) ([A-Z ]+?)(?: OF ([\w, ]+?))? ON ([\w.]+) "
            r"(?:DEFERRABLE INITIALLY DEFERRED )?FOR EACH (ROW|STATEMENT) EXECUTE FUNCTION ([\w.]+)\(\)", text
        ):
            expected.add((relation, trigger, function + "()", f"{timing} {events} FOR EACH {level}",
                          ",".join(c.strip() for c in columns.split(",")) if columns else ""))
        loop = re.search(r"FOREACH rel IN ARRAY ARRAY\[(.*?)\]", text)
        if loop:
            kind = re.search(r"TRIGGER preserve_unlinked_row (BEFORE) ([A-Z ]+?) ON %s ' 'FOR EACH (ROW) ", text)
            for relation in re.findall(r"'([\w.]+)'::regclass", loop.group(1)):
                expected.add((relation, "preserve_unlinked_row", "sv_transition.preserve_unlinked()",
                              f"{kind.group(1)} {kind.group(2)} FOR EACH {kind.group(3)}", ""))
    expected = {b for b in expected if b[2] in PROFILE["functions"]}
    observed = {(b["relation"], b["trigger"], b["function"], b["type"], ",".join(b.get("columns", [])))
                for b in PROFILE["triggerBindings"]}
    assert observed == expected and len(observed) == 59
    # withdrawal_unlink is not in the installer's clash list (it is on a ledger table the same
    # transaction creates), so only this profile pins that binding.
    assert ("sv_transition.membership_withdrawals", "withdrawal_unlink", "sv_transition.withdrawal_guard()",
            "AFTER INSERT FOR EACH ROW", "") in observed


def test_retirable_group_is_exactly_what_uninstall_drops():
    text = " ".join(sql_text("uninstall.sql").split())
    group = PROFILE["retirableGroups"]["registrationGuard"]
    dropped_triggers = set(re.findall(r"DROP TRIGGER (\w+) ON ([\w.]+);", text))
    assert {(t, r) for r, t in group["triggers"]} == dropped_triggers
    dropped_functions = {f + "()" for f in re.findall(r"DROP FUNCTION ([\w.]+)\(\);", text)}
    assert dropped_functions == {s for s, spec in PROFILE["functions"].items() if spec["group"] == "registrationGuard"}


def test_draft_profile_has_no_digests_and_pinned_profile_requires_all():
    digests = [spec["definitionSHA256"] for spec in [*PROFILE["functions"].values(), *PROFILE["callees"].values()]]
    if PROFILE["status"] == "draft":
        assert all(d is None for d in digests)
    else:
        assert all(isinstance(d, str) and tool.SHA256_RE.fullmatch(d) for d in digests)


# ---- evaluator, driven with synthetic catalogue rows -------------------------------------------

def definition(signature):
    return f"CREATE OR REPLACE FUNCTION {signature} SECURITY DEFINER -- synthetic body\n"


def acl_rows(spec, owner, schema_owner=DBA):
    return [
        {"grantee": g, "grantor": r, "privilege": p, "grantable": a}
        for g, r, p, a in tool._expected_acl(
            spec, owner, schema_owner, OPERATOR, tool.access_names(PROFILE, DATABASE_OID))
    ]


def role_of(profile, key):
    return DBA if key == "@schemaOwner" else tool.owner_role(profile, key, DATABASE_OID)


def world(pinned=True):
    profile = copy.deepcopy(PROFILE)
    rows, full = {}, []
    for signature, spec in profile["functions"].items():
        owner = role_of(profile, spec["owner"])
        row = {"signature": signature, "definer": True, "owner": owner, "config": list(spec["config"]),
               "definition": definition(signature), "acl": acl_rows(spec, owner)}
        rows[signature] = row
        full.append({"function": signature, "owner": owner, "definitionSHA256": tool._digest(row),
                     "executeGrants": [{"role": a["grantee"], "grantable": a["grantable"]}
                                       for a in row["acl"] if a["grantee"] != owner],
                     "policyKind": None, "problems": [tool.UNRECOGNIZED]})
        spec["definitionSHA256"] = tool._digest(row) if pinned else None
    for signature, spec in profile["callees"].items():
        owner = role_of(profile, spec["owner"])
        row = {"signature": signature, "definer": False, "owner": owner, "config": list(spec["config"]),
               "definition": "CREATE OR REPLACE FUNCTION " + signature + " -- invoker\n",
               "acl": acl_rows(spec, owner)}
        rows[signature] = row
        spec["definitionSHA256"] = tool._digest(row) if pinned else None
    profile["status"] = "pinned" if pinned else "draft"
    full.append({"function": "public.subject_kernel_link(uuid, character)", "owner": "inv_owner",
                 "definitionSHA256": "0" * 64, "executeGrants": [{"role": "inv_app", "grantable": False}],
                 "policyKind": "tenant-bound", "problems": []})
    triggers = [{**b, "enabled": "O", "unconditional": True, "columns": ",".join(b.get("columns", []))}
                for b in [*profile["triggerBindings"], *profile["baseTriggers"]]]
    names = {"@operator": OPERATOR, **tool.access_names(profile, DATABASE_OID)}
    for signature, roles in profile["baseGrants"].items():
        full.append({"function": signature, "owner": "inv_single_approval_owner", "definitionSHA256": "1" * 64,
                     "executeGrants": [{"role": names.get(r, r), "grantable": False} for r in roles],
                     "policyKind": "single-operator-approval", "problems": [tool.GRANTS]})
    triggers.append({"relation": "sv_transition.renewal_layouts", "trigger": "immutable_renewal_layouts",
                     "function": "sv_transition.keep_cancelled_attempt()", "enabled": "O",
                     "type": "BEFORE UPDATE OR DELETE OR TRUNCATE FOR EACH STATEMENT",
                     "unconditional": True, "columns": ""})
    seen = {
        "state": {"schema_present": True, "marker_present": True, "schema_owner": DBA, "owner_trusted": True},
        "functions": rows, "triggers": triggers, "database_oid": DATABASE_OID,
        "owners": {key: {**spec["attributes"], "rolname": role_of(profile, key), "no_config": True,
                         "no_membership": True, "writes": list(spec["allowedWrites"])}
                   for key, spec in tool.pinned_roles(profile).items()},
    }
    return full, seen, profile


def problems(full, seen, profile, operator=OPERATOR):
    return {f["function"]: f["problems"] for f in tool.evaluate(full, seen, profile, operator) if f["problems"]}


def test_complete_pinned_installation_passes_and_keeps_the_full_audit():
    full, seen, profile = world()
    findings = tool.evaluate(full, seen, profile, OPERATOR)
    assert not [f for f in findings if f["problems"]]
    assert problems(full, seen, profile, operator=None) == {
        "sv_transition.approved_kill(uuid, uuid)": ["transition_operator_unknown"],
        "sv_transition.withdrawal_now()": ["transition_operator_unknown"],
        **{signature: ["transition_operator_unknown"] for signature in PROFILE["baseGrants"]}}
    assert {f["function"] for f in findings} >= set(PROFILE["functions"]) | {"public.subject_kernel_link(uuid, character)"}


def test_base_grants_and_document_triggers_match_the_installer_and_the_sql():
    """Each extra right on an application function is one the installer's text gives, and no other."""
    text = INSTALLER + " ".join(sql_text("resume_guard_privileges.sql").split())
    lists = re.findall(r"EXECUTE ON FUNCTION ((?:inv\.\w+\([\w,]*\)[,\" ]*)+)", text)
    given = {name for listed in lists for name in re.findall(r"inv\.\w+(?=\()", listed)}
    assert {s.split("(")[0] for s in PROFILE["baseGrants"]} == given
    base = json.loads((ROOT / "tools/definer-policy.json").read_text(encoding="utf-8"))["functions"]
    for signature, roles in PROFILE["baseGrants"].items():
        assert set(base[signature]["executeRoles"]) == {r for r in roles if not r.startswith("@")}, signature
        assert roles == sorted(set(roles)), signature
    bound = {("inv.renewal_departures", (ROOT / "migrations/versions/0091_single_operator_approval.py").read_text("utf-8"))}
    bound |= {(relation, sql_text(name)) for relation, name in (
        ("sv_transition.fleet_foundings", "fleet_founding.sql"), ("sv_transition.membership_withdrawals", "device_withdrawal.sql"))}
    for relation, source in bound:
        assert re.search(r"CREATE TRIGGER single_document_use AFTER INSERT ON " + re.escape(relation)
                         + r"\s+FOR EACH ROW EXECUTE FUNCTION inv\.require_single_document_use\(\)", source), relation
    assert {(b["relation"], b["trigger"], b["type"]) for b in PROFILE["baseTriggers"]} == {
        (relation, "single_document_use", "AFTER INSERT FOR EACH ROW") for relation, _ in bound}


@pytest.mark.parametrize("change", ["missing", "extra", "grantable", "base_only"])
def test_base_grants_are_exact(change):
    for signature in PROFILE["baseGrants"]:
        full, seen, profile = world()
        finding = next(f for f in full if f["function"] == signature)
        if change == "missing":
            finding["executeGrants"].pop()
        elif change == "extra":
            finding["executeGrants"].append({"role": "inv_app", "grantable": False})
        elif change == "grantable":
            finding["executeGrants"][0]["grantable"] = True
        else:  # exactly the base policy: the installer's rights are gone
            finding["executeGrants"] = [g for g in finding["executeGrants"] if g["role"] == "inv_kernel"]
            finding["problems"] = []
        assert problems(full, seen, profile) == {signature: [tool.GRANTS]}


def test_base_grants_excuse_nothing_else():
    full, seen, profile = world()
    signature = "inv.single_use_proof(uuid, text, text)"
    next(f for f in full if f["function"] == signature)["problems"] = ["definition_differs_from_policy", tool.GRANTS]
    assert problems(full, seen, profile) == {signature: ["definition_differs_from_policy", tool.GRANTS]}
    full, seen, profile = world()
    seen["state"] = {**seen["state"], "owner_trusted": False}
    assert problems(full, seen, profile)[signature] == [tool.GRANTS]


@pytest.mark.parametrize("relation", ["inv.renewal_departures", "sv_transition.fleet_foundings", "sv_transition.membership_withdrawals"])
def test_a_missing_or_disabled_document_trigger_fails(relation):
    for change in ("missing", "disabled"):
        full, seen, profile = world()
        trigger = next(t for t in seen["triggers"] if (t["relation"], t["trigger"]) == (relation, "single_document_use"))
        if change == "missing":
            seen["triggers"].remove(trigger)
        else:
            trigger["enabled"] = "D"
        assert problems(full, seen, profile) == {"<transition trigger bindings>": [
            "transition_trigger_bindings_differ" if change == "missing" else "transition_trigger_disabled"]}


def test_draft_profile_never_passes():
    full, seen, profile = world(pinned=False)
    found = problems(full, seen, profile)
    for signature in PROFILE["functions"]:
        assert found[signature] == ["transition_definition_not_pinned"], signature
    for signature in PROFILE["callees"]:
        assert "transition_definition_not_pinned" in found[signature]


def test_functions_without_installation_fail():
    full, seen, profile = world()
    seen["state"] = {"schema_present": False, "marker_present": False, "schema_owner": None, "owner_trusted": False}
    found = problems(full, seen, profile)
    for signature in PROFILE["functions"]:
        assert found[signature] == [tool.UNRECOGNIZED, "transition_function_without_installation"]


def test_schema_without_marker_is_incomplete_and_not_resolved():
    full, seen, profile = world()
    seen["state"]["marker_present"] = False
    found = problems(full, seen, profile)
    assert found["<transition installation>"] == ["transition_installation_incomplete"]
    assert all("transition_function_without_installation" in found[s] for s in PROFILE["functions"])


def test_unknown_definer_in_the_schema_stays_unrecognized():
    full, seen, profile = world()
    full.append({"function": "sv_transition.extra()", "owner": READER, "definitionSHA256": "1" * 64,
                 "executeGrants": [], "policyKind": None, "problems": [tool.UNRECOGNIZED]})
    assert problems(full, seen, profile)["sv_transition.extra()"] == [tool.UNRECOGNIZED]


def test_other_full_audit_problems_are_not_rewritten():
    full, seen, profile = world()
    target = "sv_transition.guard_truncate()"
    next(f for f in full if f["function"] == target)["problems"].append("runtime_can_assume_function_owner")
    assert problems(full, seen, profile)[target] == [tool.UNRECOGNIZED, "runtime_can_assume_function_owner"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda r: r.update(owner="postgres"), "transition_owner_differs"),
        (lambda r: r.update(config=["search_path=public"]), "transition_search_path_differs"),
        (lambda r: r.update(config=[]), "transition_search_path_differs"),
        (lambda r: r["acl"].append({"grantee": "PUBLIC", "grantor": READER, "privilege": "EXECUTE",
                                    "grantable": False}), "execute_grants_differ_from_policy"),
        (lambda r: r["acl"][0].update(grantable=True), "execute_grants_differ_from_policy"),
        (lambda r: r.update(definition=r["definition"] + " "), "definition_differs_from_policy"),
    ],
)
def test_each_pinned_property_fails_alone(change, expected):
    full, seen, profile = world()
    target = "sv_transition.preserve_unlinked()"
    change(seen["functions"][target])
    row = seen["functions"][target]
    finding = next(f for f in full if f["function"] == target)
    finding.update(owner=row["owner"], definitionSHA256=tool._digest(row),
                   executeGrants=[{"role": a["grantee"], "grantable": a["grantable"]}
                                  for a in row["acl"] if a["grantee"] != row["owner"]])
    assert expected in problems(full, seen, profile)[target]


def test_observation_drift_between_snapshots_fails():
    full, seen, profile = world()
    target = "sv_transition.preserve_unlinked()"
    next(f for f in full if f["function"] == target)["definitionSHA256"] = "2" * 64
    assert problems(full, seen, profile)[target] == ["transition_observation_changed"]


def test_missing_function_and_partial_retirement_fail_but_full_retirement_passes():
    full, seen, profile = world()
    target = "sv_transition.bind_resume_request()"
    full[:] = [f for f in full if f["function"] != target]
    del seen["functions"][target]
    assert problems(full, seen, profile)[target] == ["expected_privileged_function_missing"]

    full, seen, profile = world()
    full[:] = [f for f in full if f["function"] != "sv_transition.guard_truncate()"]
    del seen["functions"]["sv_transition.guard_truncate()"]
    seen["triggers"] = [t for t in seen["triggers"] if t["trigger"] != "transition_guard_truncate"]
    found = problems(full, seen, profile)
    assert found["<transition group registrationGuard>"] == ["transition_group_partially_retired"]
    assert found["sv_transition.guard_truncate()"] == ["expected_privileged_function_missing"]

    full, seen, profile = world()
    group = {"sv_transition.guard_truncate()", "sv_transition.guard_registration()"}
    full[:] = [f for f in full if f["function"] not in group]
    for signature in group:
        del seen["functions"][signature]
    seen["triggers"] = [t for t in seen["triggers"] if t["function"] not in group]
    assert problems(full, seen, profile) == {}


def test_trigger_bindings_and_enablement_are_pinned():
    full, seen, profile = world()
    seen["triggers"].append({"relation": "inv.runs", "trigger": "extra", "enabled": "O", "unconditional": True,
                             "columns": "", "type": "BEFORE INSERT FOR EACH ROW",
                             "function": "sv_transition.preserve_unlinked()"})
    assert problems(full, seen, profile)["<transition trigger bindings>"] == ["transition_trigger_bindings_differ"]
    full, seen, profile = world()
    seen["triggers"][0]["enabled"] = "D"
    assert problems(full, seen, profile)["<transition trigger bindings>"] == ["transition_trigger_disabled"]


@pytest.mark.parametrize("key", ["registrationReader", "withdrawalGuard", "killProof"])
@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("rolcanlogin", True, "transition_owner_attributes_differ"),
        ("rolbypassrls", True, "transition_owner_attributes_differ"),
        ("rolinherit", True, "transition_owner_attributes_differ"),
        ("no_membership", False, "transition_owner_attributes_differ"),
        ("no_config", False, "transition_owner_attributes_differ"),
        ("writes", ["inv.runs:INSERT"], "transition_owner_can_write"),
        ("writes", ["sv_transition:CREATE"], "transition_owner_can_write"),
    ],
)
def test_each_function_owner_role_is_pinned(key, field, value, expected):
    full, seen, profile = world()
    where = f"<transition function owner {key}>"
    owner = seen["owners"][key]
    owner[field] = owner[field] + value if field == "writes" else value
    assert problems(full, seen, profile)[where] == [expected]
    seen["owners"][key] = None
    assert problems(full, seen, profile)[where] == ["transition_owner_role_missing"]


@pytest.mark.parametrize("key", ["withdrawalGuard", "killProof"])
def test_owner_writes_are_exact_both_ways(key):
    full, seen, profile = world()
    where = f"<transition function owner {key}>"
    seen["owners"][key]["writes"] = seen["owners"][key]["writes"][1:]
    assert problems(full, seen, profile)[where] == ["transition_owner_writes_missing"]
    full, seen, profile = world()
    seen["owners"][key]["writes"] = ["inv.tenant_controls:UPDATE"]
    assert problems(full, seen, profile)[where] == ["transition_owner_can_write", "transition_owner_writes_missing"]


def test_kill_proof_owner_is_the_role_of_this_database():
    full, seen, profile = world()
    target = "sv_transition.approved_kill(uuid, uuid)"
    assert seen["functions"][target]["owner"] == f"sv_kill_proof_{DATABASE_OID}"
    seen["database_oid"] = DATABASE_OID + 1
    assert "transition_owner_differs" in problems(full, seen, profile)[target]


@pytest.mark.parametrize("target", ["sv_transition.approved_kill(uuid, uuid)", "sv_transition.withdrawal_now()"])
def test_operator_grant_is_exact_and_unknown_operator_fails(target):
    full, seen, profile = world()
    assert problems(full, seen, profile, operator=None)[target] == ["transition_operator_unknown"]
    assert problems(full, seen, profile, operator="another_login")[target] == ["execute_grants_differ_from_policy"]
    full, seen, profile = world()
    row = seen["functions"][target]
    row["acl"] = [a for a in row["acl"] if a["grantee"] != OPERATOR]
    finding = next(f for f in full if f["function"] == target)
    finding["executeGrants"] = [g for g in finding["executeGrants"] if g["role"] != OPERATOR]
    assert problems(full, seen, profile)[target] == ["execute_grants_differ_from_policy"]


def test_operator_cannot_execute_the_internal_withdrawal_routines():
    for target in ("sv_transition.check_withdrawal_clear(uuid, bigint)", "sv_transition.withdrawal_guard()",
                   "sv_transition.withdrawn_command_guard()"):
        full, seen, profile = world()
        row = seen["functions"][target]
        row["acl"].append({"grantee": OPERATOR, "grantor": row["owner"], "privilege": "EXECUTE", "grantable": False})
        next(f for f in full if f["function"] == target)["executeGrants"] = [{"role": OPERATOR, "grantable": False}]
        assert problems(full, seen, profile)[target] == ["execute_grants_differ_from_policy"], target


def test_callee_is_pinned():
    full, seen, profile = world()
    seen["functions"]["sv_transition.resume_device_lock(uuid, text)"]["definer"] = True
    found = problems(full, seen, profile)["sv_transition.resume_device_lock(uuid, text)"]
    assert "transition_security_mode_differs" in found


def test_unavailable_audit_is_nonzero_and_redacted(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["check_transition_definer_profile.py", "--json"])
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://operator:must-not-print@localhost/database")

    def failed(_):
        raise RuntimeError("postgresql://operator:must-not-print@localhost/database SQL secret")

    monkeypatch.setattr(tool.full_audit, "audit", failed)
    assert tool.main() == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "unavailable", "error": "catalog_observation_failed",
                                        "unsafe": None}
    assert "must-not-print" not in captured.out + captured.err


# ---- regressions for the 71b71fad review (Gemini PROBE A, B, D) and trigger type --------------

def test_probe_a_definer_in_another_schema_between_snapshots_fails():
    full, seen, profile = world()
    seen["functions"]["public.sneaky_definer()"] = {
        "signature": "public.sneaky_definer()", "definer": True, "owner": "inv_owner", "config": [],
        "definition": "CREATE FUNCTION public.sneaky_definer() SECURITY DEFINER\n",
        "acl": [{"grantee": "PUBLIC", "grantor": "inv_owner", "privilege": "EXECUTE", "grantable": False}],
    }
    assert problems(full, seen, profile)["public.sneaky_definer()"] == ["transition_observation_changed"]


def test_probe_b_pinned_profile_requires_every_digest_even_retired(tmp_path):
    full, seen, profile = world()
    profile["functions"]["sv_transition.guard_truncate()"]["definitionSHA256"] = None
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    with pytest.raises(ValueError, match="unpinned digest"):
        tool.load_profile(path)
    profile["callees"]["sv_transition.resume_device_lock(uuid, text)"]["definitionSHA256"] = "A" * 64
    profile["functions"]["sv_transition.guard_truncate()"]["definitionSHA256"] = "0" * 64
    path.write_text(json.dumps(profile), encoding="utf-8")
    with pytest.raises(ValueError, match="unpinned digest"):
        tool.load_profile(path)


def test_draft_profile_on_a_database_without_the_ledger_equals_the_full_audit():
    full, seen, profile = world(pinned=False)
    full[:] = [f for f in full if not f["function"].startswith("sv_transition.")]
    seen["functions"] = {}
    seen["triggers"] = []
    seen["state"] = {"schema_present": False, "marker_present": False, "schema_owner": None, "owner_trusted": False}
    assert tool.evaluate(full, seen, profile, OPERATOR) == full


def test_probe_d_untrusted_schema_owner_resolves_nothing():
    full, seen, profile = world()
    seen["state"].update(schema_owner="evil_role", owner_trusted=False)
    seen["functions"]["sv_transition.resume_device_lock(uuid, text)"]["owner"] = "evil_role"
    found = problems(full, seen, profile)
    assert found["<transition installation>"] == ["transition_schema_owner_untrusted"]
    for signature in PROFILE["functions"]:
        assert found[signature] == [tool.UNRECOGNIZED, "transition_installation_untrusted"]


@pytest.mark.parametrize(
    ("trigger", "field", "value"),
    [("transition_guard_registration", "type", "AFTER INSERT OR UPDATE OR DELETE FOR EACH ROW"),
     ("transition_guard_registration", "type", "BEFORE INSERT FOR EACH ROW"),
     ("transition_guard_registration", "unconditional", False),
     ("transition_guard_registration", "columns", "kill_switch"),
     ("withdrawal_clear", "columns", ""), ("withdrawal_clear", "columns", "kill_switch,version"),
     ("withdrawal_unlink", "type", "BEFORE INSERT FOR EACH ROW")],
)
def test_trigger_type_condition_and_columns_are_pinned(trigger, field, value):
    full, seen, profile = world()
    binding = next(t for t in seen["triggers"] if t["trigger"] == trigger)
    binding[field] = value
    assert problems(full, seen, profile)["<transition trigger bindings>"] == ["transition_trigger_bindings_differ"]


@pytest.mark.parametrize(
    ("tgtype", "words"),
    [(7, "BEFORE INSERT FOR EACH ROW"), (31, "BEFORE INSERT OR UPDATE OR DELETE FOR EACH ROW"),
     (34, "BEFORE TRUNCATE FOR EACH STATEMENT"), (29, "AFTER INSERT OR UPDATE OR DELETE FOR EACH ROW")],
)
def test_trigger_type_words(tgtype, words):
    assert tool.trigger_type(tgtype) == words


def test_current_resume_close_is_a_pinned_invoker_callee():
    full, seen, profile = world()
    target = "sv_transition.current_resume_close(uuid, text, uuid)"
    assert target in PROFILE["callees"] and target not in PROFILE["functions"]
    seen["functions"][target]["acl"].append(
        {"grantee": "inv_kernel", "grantor": READER, "privilege": "EXECUTE", "grantable": False})
    assert problems(full, seen, profile)[target] == ["execute_grants_differ_from_policy"]
    full, seen, profile = world()
    seen["functions"][target]["definer"] = True
    full.append({"function": target, "owner": READER, "definitionSHA256": tool._digest(seen["functions"][target]),
                 "executeGrants": [], "policyKind": None, "problems": [tool.UNRECOGNIZED]})
    found = [f["problems"] for f in tool.evaluate(full, seen, profile) if f["function"] == target]
    assert sorted(found) == [["transition_security_mode_differs"], [tool.UNRECOGNIZED]]


# ---- declared profile for restore and landing checks -------------------------------------------

@pytest.mark.parametrize(
    ("declared", "states", "mismatch"),
    [
        ("base", [(False, False), (False, False)], False),
        ("base", [(True, True), (True, True)], True),
        ("base", [(True, False), (True, False)], True),
        ("base", [(False, False), (True, False)], True),
        ("transition", [(True, True), (True, True)], False),
        ("transition", [(False, False), (False, False)], True),
        ("transition", [(True, False), (True, False)], True),
        ("transition", [(True, True), (False, False)], True),
    ],
)
def test_declared_profile_requires_its_state_before_and_after(monkeypatch, declared, states, mismatch):
    seen = iter(states)
    calls = []
    monkeypatch.setattr(tool, "transition_state", lambda dsn, profile: next(seen))
    monkeypatch.setattr(tool.full_audit, "audit", lambda dsn: calls.append("base") or [])
    monkeypatch.setattr(tool, "audit", lambda dsn, profile, operator: calls.append(("transition", operator)) or [])
    findings = tool.audit_declared("postgresql://unused", declared, OPERATOR)
    # Exactly the declared audit runs; the other profile is never consulted.
    assert calls == (["base"] if declared == "base" else [("transition", OPERATOR)])
    assert findings == ([{"function": f"<definer profile {declared}>", "problems": [tool.PROFILE_MISMATCH]}]
                        if mismatch else [])


@pytest.mark.parametrize("declared", [None, "", "auto", "Transition"])
def test_undeclared_or_unknown_profile_is_refused(declared):
    with pytest.raises(ValueError, match="declared"):
        tool.audit_declared("postgresql://unused", declared)


def test_restore_verdict_defaults_to_base_and_never_infers(monkeypatch):
    import recovery_drill

    used = []
    monkeypatch.delenv("INV_DEFINER_PROFILE", raising=False)
    monkeypatch.delenv("INV_TRANSITION_OPERATOR", raising=False)
    monkeypatch.setattr(tool, "audit_declared", lambda dsn, declared, operator: used.append((declared, operator)) or [])
    monkeypatch.setitem(sys.modules, "check_transition_definer_profile", tool)
    assert recovery_drill._definer_verdict("postgresql://unused")["profile"] == "base"
    monkeypatch.setenv("INV_DEFINER_PROFILE", "transition")
    monkeypatch.setenv("INV_TRANSITION_OPERATOR", OPERATOR)
    verdict = recovery_drill._definer_verdict("postgresql://unused")
    assert verdict["profile"] == "transition" and verdict["status"] == "matches_reviewed_policy"
    assert verdict["policy"] == "tools/definer-policy.json+tools/definer-policy-transition.json"
    assert recovery_drill._definer_verdict("postgresql://unused", "base")["profile"] == "base"
    assert used == [("base", None), ("transition", OPERATOR), ("base", OPERATOR)]


@pytest.mark.parametrize("released", [True, False])
def test_the_profile_without_the_renewal_extension_matches_its_pin(released, monkeypatch):
    """A policy change also changes this pin, or every backup without the extension is refused."""
    monkeypatch.syspath_prepend(str(ROOT / "deploy/lan"))
    import node_restore_rebind as rebind

    audit = rebind.profile_audit
    profile = audit.load_profile() if released else audit.archived_profile()
    assert ("baseGrants" in profile) == released
    rebind.earlier_profile(profile)
