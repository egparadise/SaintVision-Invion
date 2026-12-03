---
doc_id: "HISTORY-O6-0071-RECOVERY-PREFLIGHT-RETARGET-RESTORE-ROLES-20261203-CLAUDE"
title: "0071 recovery preflight retarget and restore role prerequisites"
version: "1.1.0"
status: "review"
author: "Claude"
updated: "2026-12-03T16:30:00+09:00"
source_of_truth: "Git"
---

# Scope

- **Migration:** 0071_outbox_failure_journal, corrected source e3a8535c5a15fe3532d623bf01b7d9cddce0ba56. The SQL blob is 5324b045c54fe9b5da5cde89d97e7c5a9517bc47.
- **Branch:** the isolated composition branch `agent/claude/o6-0071-composition-pins-r2`, based on 70f2e2ba.
- **This note records:**
  - the read-only recovery preflight pin retarget;
  - the role prerequisites for restoring a 0071 database.
- **What it does not establish:** recovery-target approval, database provisioning, deployment, an operator stamp, or any change to the O6 score. Operational O6 remains NOT_REGISTERED.

# Recovery owner and approval state

- **Recovery owner:**
  - `docs/task-registry.json` assigns S11-DB (migration, restore and SLO aggregation) to Codex, with Claude as reviewer.
  - Task FLEET5-EXPIRED-POLICY-INTEGRATION-HARDENING-AND-READONLY-PREFLIGHT-R1 records that Codex implemented `tools/recovery_preflight`.
  - Root retains integration and operating authority, and custody of live inputs (`History/2026-11-18_Fleet5_recovery_integration_resume_Codex.md`, `History/2026-11-19_FLEET5_abe0c971_Recovery_Preflight_Followup_Review_Orca.md`).
- **Retarget review:** the recovery code owner accepted 089e5310 and held version 1.0.0 of this note (`.work/recovery-owner-089e5310/recovery-disposition.md`). Version 1.1.0 corrects the four findings:
  - the membership checks now cover all six runtime-to-O6 memberships;
  - every restored login binding is reconciled against authorized target principals;
  - `pg_database` is added to the read inventory;
  - the digest evidence is stated precisely.

  Version 1.1.0 awaits the recovery owner's retest.
- **Approval of a deployed recovery target:** pending with Root. The pin comment keeps "MECHANICAL, UNREVIEWED PIN"; this note does not lift it.

# Preflight retarget (commit 089e5310)

- **Change:** `tools/recovery_preflight/common.py` `SCHEMA` goes from `0070_outbox_operator_tenant` to `0071_outbox_failure_journal`.
- **Why it was needed:** the collector refuses every other revision with `DATABASE_REVISION_UNKNOWN`. A 0071 database was therefore unobservable, and the 0070 pin tests failed.
- **Why it is mechanical:** `cp.py` reads only the following, and 0071 touches none of them:
  - `inv.*` tables: control_epoch, operator_grants, project_nodes, nodes, node_channels, node_channel_audit, resources, resource_leases, execution_deliveries, tool_claims, runs;
  - `public.alembic_version`;
  - system catalogs and functions:
    - pg_roles and pg_database (reader identity: role OID, database name and OID);
    - pg_control_system() (cluster identifier);
    - pg_class, pg_namespace and pg_policy (row security and policy shape of the inv tables);
    - pg_stat_xact_user_tables (proof that nothing was written);
    - pg_current_xact_id_if_assigned(), pg_get_expr() and pg_get_userbyid().

  0071 adds only the `public.outbox_events.failure_episode` column, its triggers, three `o6_*` policies on public tables, and the new `o6` schema.
- **Tests:**
  - `tests/core/test_recovery_preflight_schema_pin.py` follows the single head.
  - `tests/integration/test_recovery_cohort_revision_pin.py` now refuses 0070 like every other foreign revision.

# Restore role prerequisites for a 0071 database

`tools/recovery_drill.py` restores with `pg_restore --exit-on-error` and keeps ownership and privileges. A database dump does not contain cluster roles, so the target cluster must already hold them.

1. **Create the three O6 roles before the restore.** Each must be exactly `NOLOGIN NOINHERIT`, without SUPERUSER, CREATEROLE, CREATEDB, REPLICATION or BYPASSRLS. This is how the migration creates them:

   ```sql
   CREATE ROLE inv_o6_guard   NOLOGIN NOINHERIT;
   CREATE ROLE inv_o6_command NOLOGIN NOINHERIT;
   CREATE ROLE inv_o6_reader  NOLOGIN NOINHERIT;
   ```

   - **Without them the restore stops** at `ALTER FUNCTION o6.capture() OWNER TO inv_o6_guard`.
   - **With them, the restore succeeds, and the facts compared in the probe equal the source:**
     - the o6 function owners, SECURITY DEFINER flags and ACLs;
     - the three trigger names and their `ENABLE ALWAYS` state;
     - the o6 policy names;
     - the journal row counts by kind;
     - the coverage start;
     - the Alembic version;
     - the full SHA-256 of each of the four definer definitions.

     These are selected facts, not a full catalogue comparison.
2. **Run the role-safety gate after provisioning and again after the restore.** `pg_restore` does not run the migration's role-safety block, and nothing in the restore path checks role attributes or memberships.

   The gate mirrors that block (`DO $roles$` in `0071_outbox_failure_journal.sql`). It refuses:
   - a missing O6 role (the migration would create it; a restore cannot, so step 1 must already have run);
   - an O6 role with SUPERUSER, CREATEROLE, CREATEDB, REPLICATION, BYPASSRLS or LOGIN;
   - `inv_app` or `inv_kernel` holding any of the three O6 roles, directly or indirectly (six memberships, tested with `pg_has_role(...,'MEMBER')`);
   - any O6 role being a member of another role;
   - any member of `inv_o6_guard`.

   It also refuses INHERIT. This is stricter than the migration, and it matches how the migration creates the roles.

   **Role-safety gate.** Every statement must return zero rows. Any row stops the restore before the database is used:

   ```sql
   SELECT r AS missing_role
   FROM unnest(ARRAY['inv_o6_guard','inv_o6_command','inv_o6_reader']) AS r
   WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = r);
   SELECT rolname AS unsafe_attributes
   FROM pg_catalog.pg_roles
   WHERE rolname IN ('inv_o6_guard','inv_o6_command','inv_o6_reader')
     AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR rolcanlogin OR rolinherit);
   SELECT runtime, target
   FROM unnest(ARRAY['inv_app','inv_kernel']) AS rt(runtime)
   CROSS JOIN unnest(ARRAY['inv_o6_guard','inv_o6_command','inv_o6_reader']) AS g(target)
   WHERE EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = runtime)
     AND EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = target)
     AND pg_catalog.pg_has_role(runtime, target, 'MEMBER');
   SELECT m.rolname AS o6_role, g.rolname AS member_of
   FROM pg_catalog.pg_auth_members a
   JOIN pg_catalog.pg_roles m ON m.oid = a.member
   JOIN pg_catalog.pg_roles g ON g.oid = a.roleid
   WHERE m.rolname IN ('inv_o6_guard','inv_o6_command','inv_o6_reader');
   SELECT m.rolname AS guard_member
   FROM pg_catalog.pg_auth_members a
   JOIN pg_catalog.pg_roles g ON g.oid = a.roleid
   JOIN pg_catalog.pg_roles m ON m.oid = a.member
   WHERE g.rolname = 'inv_o6_guard';
   ```

   Then run `tools/check_definer_functions.py` against the reviewed 0071 policy. That policy belongs to the Codex security chain and is not on this branch. Against the policy on this branch, the restored database reports the four o6 functions as `unrecognized_privileged_function` and the revision as `migration_revision_mismatch`, as expected.
3. **Reconcile every restored login binding before admitting any operational login.** `o6.login_binding` stores a role OID and a role name. It stores no cluster identifier.
   - **Restored rows prove nothing on the target.** A role OID or name from the source cluster says nothing about the principal that holds it on the target.
   - **What the probes observed:** a login recreated with the same name on another cluster got a different OID (source 20429; target 20380 in the version 1.0.0 probe and 20352 in the version 1.1.0 verification), and its use was refused until the row was updated. That is an observation, not a guarantee. A target OID can coincide with the source OID of a different principal.
   - **On the same cluster too,** a binding is valid only while the role keeps its identity and its authorization. A dropped and recreated role gets a new OID, and an OID can later be reused.

   **Procedure:**
   1. Grant `inv_o6_command` or `inv_o6_reader` to no login until reconciliation is complete.
   2. List every row with the query below.
   3. An administrator compares each row with the independently authorized target principals (role OID, role name, tenant, purpose).
   4. Delete every row that is not authorized.
   5. Correct the OID or name of an authorized row only from that authorized record.
   6. Grant the group role only after its row is reconciled.

   **Reconciliation listing.** Review every row; this listing is not a pass/fail check:

   ```sql
   SELECT b.login_name, b.login_oid, b.tenant_id, b.purpose,
          r.rolname AS role_now_at_oid,
          (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = b.login_name) AS oid_now_of_name
   FROM o6.login_binding b
   LEFT JOIN pg_catalog.pg_roles r ON r.oid = b.login_oid
   ORDER BY b.login_name;
   ```

   **Binding gate.** It runs after reconciliation and after any group grant, and it must return zero rows. A row is a role holding an O6 login group without a binding for its exact OID, name and purpose:

   ```sql
   SELECT m.rolname AS login, g.rolname AS o6_group
   FROM pg_catalog.pg_auth_members a
   JOIN pg_catalog.pg_roles g ON g.oid = a.roleid
   JOIN pg_catalog.pg_roles m ON m.oid = a.member
   WHERE g.rolname IN ('inv_o6_command','inv_o6_reader')
     AND NOT EXISTS (
       SELECT FROM o6.login_binding b
       WHERE b.login_oid = m.oid AND b.login_name = m.rolname
         AND b.purpose = CASE g.rolname WHEN 'inv_o6_command' THEN 'command' ELSE 'reader' END);
   ```

   The gate cannot tell whether a matching row is *authorized*. That remains the administrator comparison in step 3.
4. **Archive schemas.** A 0071 downgrade leaves `o6_archive_<uuid>` schemas, owned by the migrator and granted to no one. They are restored like any other schema. Their retention needs an owner decision; nothing reads them.
5. **Migrator role.** The upgrade's role-safety block refuses any member of `inv_o6_guard`, so the migration must run as a superuser-equivalent owner. On PostgreSQL 16, a non-superuser with CREATEROLE becomes a member of each role it creates. 0068 has the same precedent.

# Evidence

All runs used disposable PostgreSQL 16.9 on loopback with scram-sha-256 and CPython 3.14.7.

## Version 1.1.0 verification

- **Script and receipt:** `verify_restore_checks.py` and its receipt `restore-checks.json`. They are kept in the reviewer's scratch and not committed. Their digests and the commit they ran against are given in the handoff.
- **What it executes:** the step 1 statements, the five role-safety gate statements, the reconciliation listing and the binding gate, extracted verbatim from this file. It also runs the `DO $roles$` block, extracted verbatim from the migration file.
- **Valid restore.**
  - **Procedure:**
    1. Upgrade the source to head. It gets one login with a `command` binding and one failed outbox row.
    2. Dump it with `pg_dump -Fc`.
    3. Create a fresh target cluster with the source's other `inv%` roles and their memberships, then the three O6 roles from step 1.
    4. Restore with `pg_restore --exit-on-error`.
  - **Results:**
    - The restore returned rc 0.
    - The role-safety gate returned zero rows on the source, on the target before the restore, and on the target after the restore.
    - The binding gate returned zero rows on the source and on the restored target.
    - The migration block accepted the provisioned roles.
    - All seven compared fact groups were equal to the source, including the full SHA-256 of the four definer definitions.
  - **Missing role:** with `inv_o6_guard` dropped before the restore, the first gate statement returned it. The migration block accepted this, because it creates missing roles.
- **Forbidden configurations.** Each ran in a rolled-back transaction on the restored target. The migration block raised "unsafe existing O6 role" in each of these twelve cases, and the gate returned at least one row:
  - **The four memberships version 1.0.0 accepted:** `inv_app` and `inv_kernel` each in `inv_o6_command` and in `inv_o6_reader`. Gate statement 3 caught them.
  - **Both runtime roles in `inv_o6_guard`.** Gate statements 3 and 5 caught them.
  - **`inv_app` in `inv_o6_reader` through an intermediate role.** Gate statement 3 caught it.
  - **A login as a member of `inv_o6_guard`.** Gate statement 5 caught it.
  - **`inv_o6_command` as a member of another role.** Gate statement 4 caught it.
  - **LOGIN on `inv_o6_reader`, BYPASSRLS on `inv_o6_guard` and CREATEROLE on `inv_o6_command`.** Gate statement 2 caught them.

  INHERIT on `inv_o6_reader` was caught by gate statement 2. The migration block accepted it, as stated above.
- **Binding reconciliation.**
  1. **Right after the restore,** the listing showed the restored row at its source OID 20429, with no role at that OID and no role with that name.
  2. **A same-name login was created on the target** (OID 20352). The listing then showed `role_now_at_oid` empty and `oid_now_of_name` 20352.
  3. **The login was granted `inv_o6_command` before reconciliation.** The binding gate returned that login, and its call to `o6.current_episode` was refused with "O6 tenant authorization required".
  4. **The row was pointed at another target role's OID** (that of `inv_app`, in a rolled-back transaction). The listing showed `role_now_at_oid` = `inv_app`, which differs from `login_name`, and the binding gate returned the login.
  5. **The row was corrected to the login's target OID.** The binding gate then returned zero rows, and the login's call succeeded.
## Version 1.0.0 evidence (still valid for its scope), at commit 089e531008b47116d4612a4a97cbdeed2828c00f

- **Restore probe:** `restore-probe-089e.json`, sha256 ae0501bb016d3b5cace7853d310bd2f380f8bfb68c1fbceeef750395d5505b50.
  - Same-cluster and provisioned fresh-cluster restores: rc 0.
  - Without the O6 roles: rc 1 at the capture owner.
  - Its definer comparison used 12-hex-digit prefixes, which the version 1.1.0 verification replaces with full SHA-256 values.
- **Unit run:** 1345 passed, 1 failed, sha256 e56deb1113bb02b2670daa0175fec7b74ea5734e9b1f293041454037783bf35b.
  - The single failure is `test_object_store_locator_migration.py:190`, the definer-policy revision pin of the Codex security chain.
- **PostgreSQL integration run:** 127 passed, 1 Linux-only skip, 0 failed, sha256 11ec9f3cceca620ddab97155de6ba273dfa5f671203903c51c21b051b9ba2b33.
  - Suites: the recovery revision pin and preflight, the four real-PG suites that pin the head, outbox settlement and disposition, the O6 failure journal, and S04/S08 evidence.
  - `test_definer_audit` and `tests/test_audit_events_isolation.py` wait for the security chain's 0071 policy.
