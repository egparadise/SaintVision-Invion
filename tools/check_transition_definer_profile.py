"""Full definer audit plus the separately reviewed sv_transition profile.

``check_definer_functions.audit`` still observes every SECURITY DEFINER routine in every
schema, unchanged. This tool resolves only those findings whose single problem is
``unrecognized_privileged_function`` and whose exact signature is in
``definer-policy-transition.json``, and only on a database where the transition ledger is
installed. Everything else passes through as reported. Nothing is excluded from the full audit.

The profile pins, per function: signature, owner, ``proconfig`` (search_path), the complete
EXECUTE ACL including the owner's own entry, and the sha256 of ``pg_get_functiondef``. It
also pins, per owner role, its attributes and the exact write rights it holds in the ledger
and application schemas (none for the registration reader; the reviewed few for the
withdrawal guard and the kill proof owners), the trigger bindings with their column lists,
and the invoker routines the definer bodies call. ACL entries for the transition operator
(``@operator``, the ledger owner login the installer was given) need ``--operator-role``;
without it those routines fail as ``transition_operator_unknown``. ``accessRoles`` are logins the
installer itself creates and grants EXECUTE to (``@role:<key>`` in an ACL); their attributes and
exact write rights are pinned the same way as an owner's. A function owned by ``@schemaOwner`` runs
with the trusted installer's superuser rights, so its pinned body is its only limit. ``baseGrants`` lists, per application-schema routine that ``definer-policy.json`` already pins, the
exact EXECUTE grantees while the ledger is installed; ``baseTriggers`` lists every trigger that uses the
named application-schema routine. Any difference fails. On an installed ledger a
draft profile (unpinned digests) never passes. On a database without the ledger no transition
routine may exist, so the result is the full audit plus that refusal.

The ledger schema and its marker must belong to the owner of the ``inv`` schema, who must be a
superuser (the installer's preflight), and no other non-superuser may CREATE in it. Otherwise
nothing is resolved.

The full audit and the profile observation use two read-only snapshots. A routine that
differs between them (digest, owner or non-owner EXECUTE grantees) fails as
``transition_observation_changed``.

Restore and landing checks use ``audit_declared``: the caller declares the profile ("base" before
the transition, "transition" after it) and the database must be in exactly that state, observed
before and after the audit. On an installed ledger the audit also fails while the backup reader
lacks a schema, table or sequence, or the default privilege that covers later tables; run it on
the source periodically and immediately before every backup. Nothing is inferred from the database, so an undeclared or mixed
state can never select the wider transition allowlist; it fails as
``definer_profile_state_mismatch``.

Usage: INV_AUDIT_DSN=... INV_TRANSITION_OPERATOR=... python tools/check_transition_definer_profile.py --json
       [--expect base|transition]
Exit 0: matches both policies; 1: review required; 2: observation unavailable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_definer_functions as full_audit  # noqa: E402

PROFILE_PATH = Path(__file__).with_name("definer-policy-transition.json")
ARCHIVE_PATH = Path(__file__).with_name("definer-policy-transition-0090.json")
ARCHIVE_SHA256 = "7ea556d4f087356c7ba38a540d65a72c6f0fb2d2b1cbcc69f937248db7df6a4c"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
UNRECOGNIZED = "unrecognized_privileged_function"
GRANTS = "execute_grants_differ_from_policy"

MARKER_QUERY = """
SELECT n.oid IS NOT NULL AS schema_present,
       c.oid IS NOT NULL AS marker_present,
       pg_catalog.pg_get_userbyid(n.nspowner) AS schema_owner,
       coalesce(n.nspowner = t.nspowner AND c.relowner = n.nspowner
           AND (SELECT rolsuper FROM pg_catalog.pg_roles WHERE oid=n.nspowner)
           AND NOT EXISTS (SELECT FROM pg_catalog.pg_roles r
                           WHERE NOT r.rolsuper AND r.oid<>n.nspowner
                             AND pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE')), false) AS owner_trusted
FROM (SELECT 1) one
LEFT JOIN pg_catalog.pg_namespace n ON n.nspname=%(schema)s
LEFT JOIN pg_catalog.pg_namespace t ON t.nspname=%(trusted_owner_of)s
LEFT JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid AND c.relname=%(relation)s AND c.relkind='r'
"""
FUNCTION_QUERY = """
SELECT n.nspname||'.'||p.proname||'('||pg_catalog.oidvectortypes(p.proargtypes)||')' AS signature,
       p.prosecdef AS definer,
       pg_catalog.pg_get_userbyid(p.proowner) AS owner,
       coalesce(p.proconfig, '{}') AS config,
       pg_catalog.pg_get_functiondef(p.oid) AS definition,
       (SELECT coalesce(json_agg(json_build_object(
                  'grantee', CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END,
                  'grantor', pg_catalog.pg_get_userbyid(a.grantor),
                  'privilege', a.privilege_type,
                  'grantable', a.is_grantable)
               ORDER BY a.grantee, a.grantor, a.privilege_type), '[]'::json)
        FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) a) AS acl
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname=%(schema)s OR p.prosecdef
"""
TRIGGER_QUERY = """
SELECT c.relnamespace::regnamespace::text||'.'||c.relname AS relation, t.tgname AS trigger,
       n.nspname||'.'||p.proname||'('||pg_catalog.oidvectortypes(p.proargtypes)||')' AS function,
       t.tgenabled AS enabled, t.tgtype::int AS tgtype, t.tgqual IS NULL AS unconditional,
       coalesce((SELECT string_agg(a.attname::text, ',' ORDER BY a.attnum) FROM pg_catalog.pg_attribute a
                 WHERE a.attrelid=c.oid AND a.attnum = ANY(t.tgattr::int2[])), '') AS columns
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
WHERE NOT t.tgisinternal AND (n.nspname=%(schema)s OR p.oid IN (
    SELECT pg_catalog.to_regprocedure(f) FROM pg_catalog.unnest(%(base_functions)s::text[]) f))
"""
PROFILES = ("base", "transition")
PROFILE_MISMATCH = "definer_profile_state_mismatch"
STATE_QUERY = """
SELECT n.oid IS NOT NULL AS schema_present, c.oid IS NOT NULL AS marker_present
FROM (SELECT 1) one
LEFT JOIN pg_catalog.pg_namespace n ON n.nspname=%(schema)s
LEFT JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid AND c.relname=%(relation)s AND c.relkind='r'
"""
DATABASE_QUERY = "SELECT oid FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()"
# Every write right the role holds (directly or through PUBLIC) in the listed schemas, one
# string each: table-level, column-level where the table-level right is absent, sequence
# USAGE/UPDATE (nextval/setval) and schema CREATE.
OWNER_QUERY = """
SELECT r.rolname, r.rolcanlogin, r.rolsuper, r.rolinherit, r.rolcreaterole, r.rolcreatedb,
       r.rolreplication, r.rolbypassrls, r.rolconfig IS NULL AS no_config,
       NOT EXISTS (SELECT FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid)
           AS no_membership,
       ARRAY(
           SELECT w FROM (
               SELECT n.nspname||'.'||c.relname||':'||p AS w
               FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
               CROSS JOIN unnest(ARRAY['INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p
               WHERE n.nspname = ANY(%(write_schemas)s) AND c.relkind IN ('r','p','v','f')
                 AND pg_catalog.has_table_privilege(r.oid,c.oid,p)
               UNION ALL
               SELECT n.nspname||'.'||c.relname||'('||a.attname||'):'||p
               FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
               JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
               CROSS JOIN unnest(ARRAY['INSERT','UPDATE','REFERENCES']) p
               WHERE n.nspname = ANY(%(write_schemas)s) AND c.relkind IN ('r','p','v','f')
                 AND NOT pg_catalog.has_table_privilege(r.oid,c.oid,p)
                 AND pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,p)
               UNION ALL
               SELECT n.nspname||'.'||c.relname||':'||p
               FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
               CROSS JOIN unnest(ARRAY['USAGE','UPDATE']) p
               WHERE n.nspname = ANY(%(write_schemas)s) AND c.relkind='S'
                 AND pg_catalog.has_sequence_privilege(r.oid,c.oid,p)
               UNION ALL
               SELECT n.nspname||':CREATE' FROM pg_catalog.pg_namespace n
               WHERE n.nspname = ANY(%(write_schemas)s) AND pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE')
           ) writes ORDER BY w
       ) AS writes
FROM pg_catalog.pg_roles r WHERE r.rolname=%(role)s
"""

# What the installer gives the backup reader and the reader lacks: USAGE on every application
# schema, SELECT on every relation and sequence in them, and the default privilege with which a
# later table created by the installation owner receives the same SELECT. Direct grants only, so
# neither PUBLIC nor a membership can hide a gap.
READER = "sv_cutover_read_"
READER_QUERY = """
WITH reader AS (SELECT oid FROM pg_catalog.pg_roles WHERE rolname=%s),
spaces AS (SELECT oid, nspname, nspacl FROM pg_catalog.pg_namespace
           WHERE nspname NOT IN ('pg_catalog','information_schema') AND nspname !~ '^pg_')
SELECT 'SCHEMA' AS kind, s.nspname::text AS schema, ''::text AS object FROM spaces s
WHERE NOT EXISTS (SELECT FROM pg_catalog.aclexplode(s.nspacl) a JOIN reader r ON r.oid=a.grantee
                  WHERE a.privilege_type='USAGE')
UNION ALL
SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, s.nspname::text, c.relname::text
FROM pg_catalog.pg_class c JOIN spaces s ON s.oid=c.relnamespace
WHERE c.relkind IN ('r','p','v','m','f','S')
  AND NOT EXISTS (SELECT FROM pg_catalog.aclexplode(c.relacl) a JOIN reader r ON r.oid=a.grantee
                  WHERE a.privilege_type='SELECT')
UNION ALL
SELECT 'DEFAULT', s.nspname::text, k.kind
FROM spaces s CROSS JOIN (VALUES ('r'),('S')) k(kind)
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_default_acl d
                  CROSS JOIN LATERAL pg_catalog.aclexplode(d.defaclacl) a JOIN reader r ON r.oid=a.grantee
                  WHERE d.defaclnamespace=s.oid AND d.defaclobjtype=k.kind::"char" AND a.privilege_type='SELECT'
                    AND d.defaclrole=(SELECT nspowner FROM pg_catalog.pg_namespace WHERE nspname='sv_transition'))
ORDER BY 1,2,3
"""


def load_profile(path: Path = PROFILE_PATH) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        value.get("version") != 1
        or value.get("status") not in {"draft", "pinned"}
        or not value.get("functions")
        or not isinstance(value.get("installationMarker"), dict)
        or not isinstance(value.get("functionOwners"), dict)
        or not value["functionOwners"]
    ):
        raise ValueError("Transition definer profile is unavailable")
    owners = value["functionOwners"]
    access = value.get("accessRoles", {})
    if not isinstance(access, dict) or set(access) & set(owners):
        raise ValueError("Transition definer profile access roles are malformed")
    for owner in [*owners.values(), *access.values()]:
        if (
            not isinstance(owner.get("role") or owner.get("roleTemplate"), str)
            or not isinstance(owner.get("attributes"), dict)
            or not isinstance(owner.get("noWriteSchemas"), list)
            or not isinstance(owner.get("allowedWrites"), list)
        ):
            raise ValueError("Transition definer profile owner is malformed")
    groups = value.get("retirableGroups", {})
    for spec in [*value["functions"].values(), *value.get("callees", {}).values()]:
        if spec.get("owner") not in owners and spec.get("owner") != "@schemaOwner":
            raise ValueError("Transition definer profile owner is unknown")
        if not isinstance(spec.get("acl"), list) or not isinstance(spec.get("config"), list):
            raise ValueError("Transition definer profile entry is malformed")
        if spec["config"] != [full_audit.FIXED_SEARCH_PATH]:
            raise ValueError("Transition definer profile search_path is not fixed")
        named = {name for entry in spec["acl"] for name in (entry["grantee"], entry["grantor"])
                 if name.startswith("@role:")}
        if named - {"@role:" + key for key in (*access, *owners)}:
            raise ValueError("Transition definer profile access role is unknown")
        if spec.get("group") is not None and spec["group"] not in groups:
            raise ValueError("Transition definer profile group is unknown")
        # A pinned profile pins every digest, including routines a retired group no longer has.
        if value["status"] == "pinned" and not SHA256_RE.fullmatch(str(spec.get("definitionSHA256"))):
            raise ValueError("Pinned transition definer profile has an unpinned digest")
    named = {name for roles in value.get("baseGrants", {}).values() for name in roles if name.startswith("@")}
    if named - {"@operator", *("@role:" + key for key in (*access, *owners))}:
        raise ValueError("Transition definer profile access role is unknown")
    if not isinstance(value.get("schemaOwner", {}).get("sameAsOwnerOf"), str):
        raise ValueError("Transition definer profile requires the trusted schema owner")
    if any(not isinstance(b.get("type"), str) for b in value.get("triggerBindings", [])):
        raise ValueError("Transition trigger bindings require a type")
    return value


def archived_profile() -> dict:
    """The ledger installation released with 0090, for archives taken before 0091."""
    value = load_profile(ARCHIVE_PATH)
    if hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("archived transition profile differs")
    return value


def trigger_type(tgtype: int) -> str:
    """pg_trigger.tgtype as CREATE TRIGGER words, e.g. 'BEFORE INSERT OR UPDATE FOR EACH ROW'."""
    timing = "INSTEAD OF" if tgtype & 64 else "BEFORE" if tgtype & 2 else "AFTER"
    events = [name for bit, name in ((4, "INSERT"), (16, "UPDATE"), (8, "DELETE"), (32, "TRUNCATE"))
              if tgtype & bit]
    return f"{timing} {' OR '.join(events)} FOR EACH {'ROW' if tgtype & 1 else 'STATEMENT'}"


def _owner_name(placeholder: str, owner: str, schema_owner: str | None, operator: str | None = None,
                access: dict | None = None) -> str:
    return {"@owner": owner, "@schemaOwner": schema_owner, "@operator": operator,
            **(access or {})}.get(placeholder, placeholder)


def pinned_roles(profile: dict) -> dict:
    """Function owners and access roles by key; both get the same attribute and write checks."""
    return {**profile["functionOwners"], **profile.get("accessRoles", {})}


def owner_role(profile: dict, key: str, database_oid: int | None) -> str | None:
    """The concrete role name of a pinned role key (role templates name the database OID)."""
    spec = pinned_roles(profile)[key]
    if "role" in spec:
        return spec["role"]
    return None if database_oid is None else spec["roleTemplate"].format(databaseOid=database_oid)


def access_names(profile: dict, database_oid: int | None) -> dict:
    return {"@role:" + key: owner_role(profile, key, database_oid) for key in pinned_roles(profile)}


def _uses_operator(spec: dict) -> bool:
    return any("@operator" in (entry["grantee"], entry["grantor"]) for entry in spec["acl"])


def _expected_acl(spec: dict, owner: str, schema_owner: str | None, operator: str | None = None,
                  access: dict | None = None) -> list:
    return sorted(
        (
            _owner_name(entry["grantee"], owner, schema_owner, operator, access),
            _owner_name(entry["grantor"], owner, schema_owner, operator, access),
            entry["privilege"],
            bool(entry["grantable"]),
        )
        for entry in spec["acl"]
    )


def _observed_acl(row: dict) -> list:
    return sorted((a["grantee"], a["grantor"], a["privilege"], bool(a["grantable"])) for a in row["acl"])


def _digest(row: dict) -> str:
    return hashlib.sha256(row["definition"].encode("utf-8")).hexdigest()


def _compare(spec: dict, row: dict, owner: str, schema_owner: str | None, definer: bool,
             operator: str | None = None, access: dict | None = None) -> list[str]:
    problems = []
    pinned = spec.get("definitionSHA256")
    if not isinstance(pinned, str) or not SHA256_RE.fullmatch(pinned):
        problems.append("transition_definition_not_pinned")
    elif _digest(row) != pinned:
        problems.append("definition_differs_from_policy")
    if row["definer"] is not definer:
        problems.append("transition_security_mode_differs")
    if row["owner"] != owner:
        problems.append("transition_owner_differs")
    if list(row["config"]) != spec["config"]:
        problems.append("transition_search_path_differs")
    if _uses_operator(spec) and not operator:
        problems.append("transition_operator_unknown")
    elif _observed_acl(row) != _expected_acl(spec, owner, schema_owner, operator, access):
        problems.append("execute_grants_differ_from_policy")
    return problems


def observe(dsn: str, profile: dict) -> dict:
    """One read-only snapshot of everything the profile pins. Never executes the routines."""
    marker = profile["installationMarker"]
    with full_audit.catalog_cursor(dsn) as conn:
        state = conn.execute(
            MARKER_QUERY, {**marker, "trusted_owner_of": profile["schemaOwner"]["sameAsOwnerOf"]}
        ).fetchone()
        functions = {r["signature"]: r for r in conn.execute(FUNCTION_QUERY, marker).fetchall()}
        triggers = [{**t, "type": trigger_type(t["tgtype"])}
                    for t in conn.execute(TRIGGER_QUERY, {**marker, "base_functions": sorted(
                        {b["function"] for b in profile.get("baseTriggers", [])})}).fetchall()]
        database_oid = conn.execute(DATABASE_QUERY).fetchone()["oid"]
        owners = {}
        for key, spec in pinned_roles(profile).items():
            owners[key] = conn.execute(OWNER_QUERY, {
                "role": owner_role(profile, key, database_oid), "write_schemas": spec["noWriteSchemas"],
            }).fetchone()
    return {"state": state, "functions": functions, "triggers": triggers, "owners": owners,
            "database_oid": database_oid}


def evaluate(full: list[dict], seen: dict, profile: dict, operator: str | None = None) -> list[dict]:
    """Combine the unchanged full audit with the profile observation."""
    schema = profile["installationMarker"]["schema"]
    database_oid = seen.get("database_oid")
    expected = profile["functions"]
    groups = profile.get("retirableGroups", {})
    state = seen["state"]
    present = bool(state["schema_present"] and state["marker_present"])
    installed = present and state["owner_trusted"] is True
    schema_owner = state["schema_owner"]
    rows = seen["functions"]
    access = access_names(profile, database_oid)
    findings: list[dict] = []

    def expected_owner(spec: dict) -> str | None:
        return schema_owner if spec["owner"] == "@schemaOwner" else owner_role(profile, spec["owner"], database_oid)

    if state["schema_present"] and not state["marker_present"]:
        findings.append({"function": "<transition installation>",
                         "problems": ["transition_installation_incomplete"]})
    if present and not installed:
        findings.append({"function": "<transition installation>",
                         "problems": ["transition_schema_owner_untrusted"]})

    base_grants = profile.get("baseGrants", {})

    def granted(finding: dict) -> dict:
        """Resolve only the reviewed installer grants, and refuse when one of them is absent."""
        signature, problems = finding["function"], list(finding["problems"])
        if not installed or signature not in base_grants or not set(problems) <= {GRANTS}:
            return finding
        roles = [_owner_name(name, "", schema_owner, operator, access) for name in base_grants[signature]]
        grants = finding.get("executeGrants", [])
        if None in roles:
            problems = ["transition_operator_unknown"]
        elif any(g["grantable"] for g in grants) or sorted(g["role"] for g in grants) != sorted(roles):
            problems = [GRANTS]
        else:
            problems = [] if profile["status"] == "pinned" else ["transition_profile_not_pinned"]
        return {**finding, "problems": problems}

    def in_scope(signature: str) -> bool:
        return signature in expected or signature.startswith(schema + ".")

    for finding in full:
        signature = finding["function"]
        problems = list(finding["problems"])
        if not in_scope(signature) or UNRECOGNIZED not in problems:
            findings.append(granted(finding))
            continue
        if not installed:
            problems.append("transition_installation_untrusted" if present
                            else "transition_function_without_installation")
        elif signature in expected and [p for p in problems if p != full_audit.PATH_PROBLEM] == [UNRECOGNIZED]:
            row = rows.get(signature)
            if row is None:
                problems.append("transition_observation_changed")
            else:
                spec = expected[signature]
                found = _compare(spec, row, expected_owner(spec), schema_owner, True, operator, access)
                grantees = sorted(g["role"] for g in finding.get("executeGrants", []))
                if (
                    finding.get("definitionSHA256") != _digest(row)
                    or finding.get("owner") != row["owner"]
                    or grantees != sorted(a[0] for a in _observed_acl(row) if a[0] != row["owner"])
                ):
                    found.append("transition_observation_changed")
                if not found and profile["status"] != "pinned":
                    found.append("transition_profile_not_pinned")
                # The profile cannot excuse the search_path rule of the full audit.
                problems = found + [p for p in problems if p == full_audit.PATH_PROBLEM]
        findings.append({**finding, "problems": problems,
                         "policyKind": expected.get(signature, {}).get("kind") if not problems
                         else finding.get("policyKind")})

    # Any definer routine in any schema that the second snapshot sees and the full audit did
    # not report appeared between the snapshots: refuse it rather than leave it unaudited.
    observed = {f["function"] for f in full}
    for signature, row in rows.items():
        if row["definer"] and signature not in observed:
            findings.append({"function": signature, "problems": ["transition_observation_changed"]})
    if not installed:
        return findings

    retired = set()
    for name, group in groups.items():
        members = [s for s, spec in expected.items() if spec.get("group") == name]
        present = [s for s in members if s in rows]
        bound = {(t["relation"], t["trigger"]) for t in seen["triggers"]}
        group_triggers = {tuple(t) for t in group["triggers"]}
        if not present and not (bound & group_triggers):
            retired.add(name)
        elif present and (len(present) != len(members) or not group_triggers <= bound):
            findings.append({"function": "<transition group " + name + ">",
                             "problems": ["transition_group_partially_retired"]})
    for signature, spec in expected.items():
        if signature not in observed and spec.get("group") not in retired:
            findings.append({"function": signature, "problems": ["expected_privileged_function_missing"]})

    for signature, spec in profile.get("callees", {}).items():
        row = rows.get(signature)
        problems = (["transition_callee_missing"] if row is None
                    else _compare(spec, row, expected_owner(spec), schema_owner, False, operator, access))
        if row is not None and not problems and profile["status"] != "pinned":
            problems.append("transition_profile_not_pinned")
        findings.append({"function": signature, "policyKind": "transition-callee", "problems": problems})

    expected_bindings = {
        (b["relation"], b["trigger"], b["function"], b["type"], True, ",".join(b.get("columns", [])))
        for b in profile["triggerBindings"]
        if expected.get(b["function"], {}).get("group") not in retired
    } | {(b["relation"], b["trigger"], b["function"], b["type"], True, "") for b in profile.get("baseTriggers", [])}
    # Non-definer trigger routines in the schema (immutability guards) are outside this profile.
    base_functions = {b["function"] for b in profile.get("baseTriggers", [])}
    pinned_triggers = [t for t in seen["triggers"] if t["function"] in expected or t["function"] in base_functions]
    observed_bindings = {
        (t["relation"], t["trigger"], t["function"], t["type"], t["unconditional"], t["columns"])
        for t in pinned_triggers
    }
    disabled = any(t["enabled"] != "O" for t in pinned_triggers)
    findings.append({
        "function": "<transition trigger bindings>",
        "problems": ([] if observed_bindings == expected_bindings else ["transition_trigger_bindings_differ"])
        + (["transition_trigger_disabled"] if disabled else []),
    })

    for key, spec in pinned_roles(profile).items():
        role = seen["owners"].get(key)
        owner_problems = []
        if role is None:
            owner_problems.append("transition_owner_role_missing")
        else:
            if any(role[name] is not value for name, value in spec["attributes"].items()):
                owner_problems.append("transition_owner_attributes_differ")
            if not (role["no_config"] and role["no_membership"]):
                owner_problems.append("transition_owner_attributes_differ")
            writes, allowed = set(role["writes"]), set(spec["allowedWrites"])
            if writes - allowed:
                owner_problems.append("transition_owner_can_write")
            if allowed - writes:
                owner_problems.append("transition_owner_writes_missing")
        kind = "function owner" if key in profile["functionOwners"] else "access role"
        findings.append({"function": f"<transition {kind} {key}>", "problems": sorted(set(owner_problems))})
    return findings


def audit(dsn: str, profile: dict | None = None, operator: str | None = None, *, archive=None) -> list[dict]:
    profile = profile or load_profile()
    full = full_audit.audit(dsn, archive=archive) if archive else full_audit.audit(dsn)
    seen = observe(dsn, profile)
    findings = evaluate(full, seen, profile, operator)
    if seen["state"]["schema_present"] and seen["state"]["marker_present"]:
        findings.append(reader_finding(dsn))
        if "0090_renewal_departures.sql" in profile["source"]["sqlSHA256"]:
            from install_renewal_departures import table_guards
            with full_audit.catalog_cursor(dsn) as cur:
                try:
                    if not cur.execute("""SELECT to_regclass('inv.renewal_departures') IS NOT NULL
                            AND to_regclass('inv.renewal_departure_closures') IS NOT NULL AS complete"""
                            ).fetchone()["complete"]:
                        findings.append({"function": "<renewal evidence>", "problems": ["renewal_tables_missing"]})
                    elif seen["owners"]["departureGuard"] is None:
                        findings.append({"function": "<renewal evidence>", "problems": ["renewal_guard_role_missing"]})
                    else:
                        table_guards(cur.connection,operator)
                except ValueError:
                    findings.append({"function":"<renewal evidence>", "problems":["renewal_protection_differs"]})
    return findings


def reader_finding(dsn: str) -> dict:
    """The backup reader can read everything a backup must contain, now and for later tables.

    A table without this grant leaves a backup that the reader cannot take and a restore cannot
    rebind, so the periodic check and the check before a backup fail on it.
    """
    with full_audit.catalog_cursor(dsn) as conn:
        role = READER + str(conn.execute(DATABASE_QUERY).fetchone()["oid"])
        known = conn.execute("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=%s", (role,)).fetchone()
        rows = conn.execute(READER_QUERY, (role,)).fetchall() if known else []
    missing = [f"{r['kind']} {r['schema']}{'.' if r['object'] else ''}{r['object']}" for r in rows]
    return {
        "function": "<transition backup reader>",
        "problems": (["transition_reader_role_missing"] if not known
                     else ["transition_reader_access_missing"] if missing else []),
        "missing": missing,
    }


def transition_state(dsn: str, profile: dict) -> tuple[bool, bool]:
    """(ledger schema present, installation marker present), from one read-only snapshot."""
    with full_audit.catalog_cursor(dsn) as conn:
        row = conn.execute(STATE_QUERY, profile["installationMarker"]).fetchone()
    return (row["schema_present"], row["marker_present"])


def audit_declared(dsn: str, declared: str, operator: str | None = None, profile: dict | None = None, *, archive=None) -> list[dict]:
    """Audit against exactly the declared profile; the database must be in that profile's state.

    "base": no transition ledger schema, and only ``definer-policy.json`` applies (the full audit).
    "transition": the installed ledger, and the full audit plus this pinned profile.
    The state is observed before and after the audit; any other or changing state fails.
    """
    if declared not in PROFILES:
        raise ValueError("Definer profile must be declared as base or transition")
    profile = profile or load_profile()
    expected = (False, False) if declared == "base" else (True, True)
    before = transition_state(dsn, profile)
    if archive:
        if declared == "base" and archive == "0089_project_authority":
            raise ValueError("historical transition restore only")
        findings = (full_audit.audit(dsn, archive=archive) if declared == "base"
                    else audit(dsn, profile, operator, archive=archive))
    else:
        findings = full_audit.audit(dsn) if declared == "base" else audit(dsn, profile, operator)
    after = transition_state(dsn, profile)
    if before != expected or after != expected:
        findings.append({"function": f"<definer profile {declared}>", "problems": [PROFILE_MISMATCH]})
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.getenv("INV_AUDIT_DSN"),
                        help="prefer INV_AUDIT_DSN to command-line secrets")
    parser.add_argument("--operator-role", default=os.getenv("INV_TRANSITION_OPERATOR"),
                        help="the ledger owner login the installer granted withdrawal_now and approved_kill to")
    parser.add_argument("--expect", choices=PROFILES,
                        help="require this database state and profile (restore and landing checks)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if not args.dsn:
            raise ValueError("Missing audit connection")
        findings = (audit_declared(args.dsn, args.expect, args.operator_role) if args.expect
                    else audit(args.dsn, operator=args.operator_role))
        holders = full_audit.temporary_right_holders(args.dsn)
    except Exception:
        # Same redaction rule as the full audit: never print driver text or a partial pass.
        value = {"status": "unavailable", "error": "catalog_observation_failed", "unsafe": None}
        print(json.dumps(value) if args.json else "Transition definer audit unavailable; no pass recorded.")
        return 2
    unsafe = sum(bool(f["problems"]) for f in findings)
    status = "requires_review" if unsafe else "matches_reviewed_policy"
    if args.json:
        print(json.dumps({"status": status, "functions": findings, "unsafe": unsafe,
                          "temporaryRightByNature": holders}, indent=2))
    else:
        print(status)
        for finding in findings:
            print(f"  {finding['function']}: {', '.join(finding['problems']) or 'matches policy'}")
            for name in finding.get("missing", ()):
                print(f"    missing: {name}")
        for holder in holders:
            print(f"  temporary right by nature: {holder['role']} ({holder['reason']})")
    return 1 if unsafe else 0


if __name__ == "__main__":
    raise SystemExit(main())
