---
doc_id: "HISTORY-IN6-PRODUCER-STATUS-DOMAIN"
title: "IN-6 restore-manifest producer: project and account status limited to the deployed schema domain"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-01T15:40:00+09:00"
source_of_truth: "Git"
---

## Outcome

Codex's independent evidence 79d57a40 (`agent/codex/in6-project-status-independent-20261201`) accepted the source-agreement check at 8db2b6bf. It also showed a gap: two matching unknown strings, or two matching whitespace-padded strings, passed the check and reached the manifest. The coordinator asked for the applicable versioned contract to be checked (handoff msg_b8ff037396a0).

The domain applies, and the deployed schema enforces it, so the producer now enforces it too. The same gap existed for the account status, which has an enforced domain as well, so it is closed in the same revision. The role is the one field whose domain is not enforced by the database. It remains an open decision and is documented below.

This revision is the second commit on `agent/claude/in6-flag-literals-review`. Its parent is 7fdea0d2, the flag-literal review [[2026-12-01_IN6_Restore_Manifest_Producer_Flag_Literals_Review]]. The project-status revision 8db2b6bf is unchanged. [[2026-12-01_IN6_Restore_Manifest_Producer_Project_Status_Repair]]

## Contract evidence at the pinned API source 96afd799

| Field | Database at schema 0068 | API contract | Historical rows | Decision |
|---|---|---|---|---|
| `public.projects.status` | `CHECK (status IN ('active','archived'))`, from `migrations/versions/0001_s02_baseline.py:135`. No later migration up to 0068 drops or alters it. The offline 0068 schema used by the acceptance package still carries `ck_projects_status_allowed`. | `ProjectStatusRequest` uses the pattern `^(active|archived)$`, and `ProjectStatusResponse` is an enum of active and archived. | Every row the database accepted is in the domain. | **Enforced** |
| `public.users.status` | `CHECK (status IN ('active','suspended','retired'))`, from `0001_s02_baseline.py:92`; also unchanged, and `ck_users_status_allowed` is present at 0068. | The `userStatus` field of the permission response is a free string; the database constraint is the contract. | Every row is in the domain. | **Enforced** |
| `public.project_members.role_code` | `VARCHAR(64) NOT NULL` with no CHECK. | Only the write contract `member-role-request` closes the role to `owner`, `maintainer`, `operator`, `approver` or `viewer`. The permission response, which is source S13, is free text. `business_auth.py` grants request and approve rights for listed roles only. | A row written before the pattern, or by another path, can hold any string of up to 64 characters. | **Undecided, unchanged** |

**Where S13 comes from.** The pre-incident capture script `capture_actual_dashboard_contract_inputs_r1.py.txt` reads S13 from `/v1/projects/{project}/permissions/me`, not from the kernel's `/v1/projects/{project}/permission`. At 96afd799 the kernel route returns only `projectId`, `userId`, `roleCode`, `canRequest` and `canApprove`.

The `permissions/me` route is `src/saintvision/api/v1/settings.py:63`, which calls `require_project_access` and then `effective_permission` in `src/saintvision/services/settings.py`. That function returns `projectStatus = public.projects.status` and `userStatus = public.users.status`, both read straight from the constrained columns. So both cited sources describe the same constrained columns, and the CHECK domains apply to the input.

The domain check is exact membership, so a padded value (`"active "`), a value differing only in case (`"Archived"`) or an unknown value (`"closed"`) stops the build. The domains are recorded as the new pinned code fact C06. The producer verifies both CHECK strings in the pinned migration through `git show 96afd799:…` before building, as it already does for C01–C05.

### The role decision

The role decision belongs to the role-model owner, Root, with Claude. There are two options:

- Enforce the closed write-contract set. A pre-incident row outside it would then stop the build, even though the database could legally hold it.
- Keep evidence-only validation, where the two sources must agree on a non-empty string.

The regression pins the current evidence-only behaviour, so any change to it must be deliberate:

- A matching `"superuser"` is emitted.
- A matching `"owner "` with a trailing space is emitted.

## Canonical outputs

- **Manifest:** `pre-incident-expected-manifest.json` rebuilds byte-identical (331d2aa9…e989), because the real values are `active`.
- **Provenance:** `provenance.json` changes from the 8db2b6bf version, 0e2a4902…fb91, to d9e62a95…b561. The change adds the C06 code fact (blob cff8de79) and adds `C06` to the basis of `accounts[0].status` and of `projects[0].status/kernel_link`, with an updated note. See `provenance.diff`; it carries no identity value.
- **Replacing the operations copy:** this producer must be installed together with this provenance.

## Checks

The 64-case regression `test_manifest_evidence_fields_v4.py` contains:

- the 52 cases of the flag review;
- for project status: explicit agreement on active, a matching unknown value, matching padded values with leading and trailing spaces, a matching case variant, and padded against plain;
- for account status: agreement on retired, a matching unknown value, a matching padded value, and a matching case variant;
- the two role cases that pin evidence-only behaviour.

Both valid project statuses are covered by the control case (active) and the agreed-archived case.

| Producer | py 3.10.11 | py 3.14.7 |
|---|---|---|
| 8053cef6 (original) | 8/64 | 8/64 |
| 8d27f999 (79d5c963) | 27/64 | 27/64 |
| 3906d3b9 (8db2b6bf) | 36/64 | 36/64 |
| 3eca0abc (7fdea0d2) | 57/64 | 57/64 |
| ba1f3dbe (this revision) | 64/64 | 64/64 |

At 7fdea0d2 all seven failures are unknown, padded or case-variant statuses being emitted.

`--check` with the regenerated provenance passes, and `acceptance.test.mjs` passes 40/40 on PGlite 0.3.14. All runs used disposable package copies. The operations copies, live systems and acceptance policy are unchanged.

## Next owner

- **Codex:** independent replay of this revision.
- **Root, with Claude:** the role-domain decision and the `idp_enabled` decision from the flag review.
- **Claude:** replace the operations producer and provenance together after acceptance.

## Evidence

`Evidence/in6-status-domain/`:

- `build_manifest.py`: sha256 ba1f3dbe16c3bb3e7b476b332e5dde004a91ab94830160d98c1b1101ab25f5d2.
- `build_manifest.patch`: against 3eca0abc.
- `provenance.diff`
- `test_manifest_evidence_fields_v4.py`: sha256 9d13139a3450878366ab48f4b79b1db354626493b4fe1f1d418f3f8ef3995b36.
- `regression-{orig,v1,v2,v3,v4}-py3.{10,14}.json`
- `acceptance-v4.txt`
