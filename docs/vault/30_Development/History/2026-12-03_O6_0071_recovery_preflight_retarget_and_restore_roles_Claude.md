---
doc_id: "HISTORY-O6-0071-RECOVERY-PREFLIGHT-RETARGET-RESTORE-ROLES-20261203-CLAUDE"
title: "0071 recovery preflight retarget and restore role prerequisites"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-03T15:45:00+09:00"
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
- **Retarget review:** pending with Codex, the recovery owner.
- **Approval of a deployed recovery target:** pending with Root. The pin comment keeps "MECHANICAL, UNREVIEWED PIN" until both are given.

# Preflight retarget (commit 089e5310)

- **Change:** `tools/recovery_preflight/common.py` `SCHEMA` goes from `0070_outbox_operator_tenant` to `0071_outbox_failure_journal`.
- **Why it was needed:** the collector refuses every other revision with `DATABASE_REVISION_UNKNOWN`. A 0071 database was therefore unobservable, and the 0070 pin tests failed.
- **Why it is mechanical:** `cp.py` reads only the following, and 0071 touches none of them:
  - `inv.*` tables: control_epoch, operator_grants, project_nodes, nodes, node_channels, node_channel_audit, resources, resource_leases, execution_deliveries, tool_claims, runs;
  - `public.alembic_version`;
  - system catalogs: pg_roles, pg_class, pg_namespace, pg_policy, pg_control_system, pg_stat_xact_user_tables.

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
   - **With them, the restored database matches the source:** o6 owners, SECURITY DEFINER flags, ACLs, the three `ENABLE ALWAYS` triggers, the policies, the journal, coverage, the Alembic version, and the four definer digests.
2. **Verify role safety after provisioning and after the restore.** `pg_restore` does not run the migration's role-safety block, and nothing in the restore path checks role memberships. A pre-provisioned `inv_o6_guard` that has a member would go unnoticed. That would let the member assume the definer owner. Every query below must return false or zero before the restored database is used:

   ```sql
   SELECT rolname FROM pg_roles WHERE rolname LIKE 'inv_o6_%'
      AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR rolcanlogin OR rolinherit);
   SELECT count(*) FROM pg_auth_members WHERE roleid='inv_o6_guard'::regrole;              -- 0
   SELECT count(*) FROM pg_auth_members WHERE member IN ('inv_o6_guard'::regrole,'inv_o6_command'::regrole,'inv_o6_reader'::regrole);  -- 0
   SELECT pg_has_role('inv_app','inv_o6_guard','MEMBER') OR pg_has_role('inv_kernel','inv_o6_guard','MEMBER');  -- false
   ```

   Then run `tools/check_definer_functions.py` against the reviewed 0071 policy.
3. **Rebind logins after a cross-cluster restore.** `o6.login_binding` stores the role OID and the name.
   - A login recreated with the same name on another cluster gets a different OID (source 20429, target 20380 in the probe). It is refused with "O6 tenant authorization required" until an administrator updates its binding.
   - Membership in `inv_o6_command` or `inv_o6_reader` must also be granted again.
   - On the same cluster, bindings remain valid.
4. **Archive schemas.** A 0071 downgrade leaves `o6_archive_<uuid>` schemas, owned by the migrator and granted to no one. They are restored like any other schema. Their retention needs an owner decision; nothing reads them.
5. **Migrator role.** The upgrade's role-safety block refuses any member of `inv_o6_guard`, so the migration must run as a superuser-equivalent owner. On PostgreSQL 16, a non-superuser with CREATEROLE becomes a member of each role it creates. 0068 has the same precedent.

# Evidence

All runs used disposable PostgreSQL 16.9 on loopback with scram-sha-256 and CPython 3.14.7, at commit 089e531008b47116d4612a4a97cbdeed2828c00f.

- **Restore probe:** two clusters; source upgraded to head, with a bound command login and one parked row.
  - **Steps:**
    - `pg_dump -Fc`;
    - restore into the same cluster: rc 0, all facts equal;
    - restore into a fresh cluster holding every other `inv%` role but not the O6 roles: rc 1, at the capture owner;
    - provision the three roles exactly as above, then restore: rc 0, all facts equal;
    - recreate the login: refused until rebound, then allowed;
    - add a member to the guard on the target: nothing in the restore path reports it, so the explicit check in step 2 is required.
  - **Receipt:** `restore-probe-089e.json`, sha256 ae0501bb016d3b5cace7853d310bd2f380f8bfb68c1fbceeef750395d5505b50. Kept in the reviewer's scratch, not committed.
- **Unit run:** 1345 passed, 1 failed, sha256 e56deb1113bb02b2670daa0175fec7b74ea5734e9b1f293041454037783bf35b.
  - The run covers the head pins, the recovery pin, the rehearsal manifest, the migration census, the AC-11 importers, and the S04/S08 collector.
  - The single failure is `test_object_store_locator_migration.py:190`, which ties the definer-policy revision to the head. That pin belongs to the Codex security chain.
- **PostgreSQL integration run:** 127 passed, 1 skipped, 0 failed, sha256 11ec9f3cceca620ddab97155de6ba273dfa5f671203903c51c21b051b9ba2b33.
  - The skipped case is `test_provisioned_reader_path_in_private_mount_namespace`, which requires Linux.
  - Suites:
    - recovery cohort revision pin and recovery cohort preflight;
    - the four real-PG suites that pin the head (eval suite, model-version digest, model-version measurements, release acceptance resolver);
    - outbox settlement and outbox disposition;
    - the O6 failure journal;
    - S04/S08 operational evidence.
  - `test_definer_audit` and `tests/test_audit_events_isolation.py` were excluded. They wait for the security chain's 0071 policy.
