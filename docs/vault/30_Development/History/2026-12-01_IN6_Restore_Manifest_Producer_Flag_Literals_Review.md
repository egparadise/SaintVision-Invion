---
doc_id: "HISTORY-IN6-PRODUCER-FLAG-LITERALS-REVIEW"
title: "IN-6 restore-manifest producer: kernel, identity-provider and grant flag literals"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-01T15:20:00+09:00"
source_of_truth: "Git"
---

## Outcome

Claude assessed the boolean literals that remained in the IN-6 pre-incident manifest producer after the project-status repair. Each field was compared with three things:

- what the README and the acceptance SQL say the field means;
- what the pinned pre-incident sources at 44af9eff record for it;
- the value the producer emits, checked on synthetic fixtures that include false, missing, null and non-boolean values.

Two kinds of field were confirmed mismatches and are fixed: the grant flags, and the project's kernel-link `kernel_enabled`. One field, the account's `idp_enabled`, is genuinely undecided and stays unchanged. All other fields are either intentional constants or constants guarded by evidence.

Dispatch: task_35450c2d182f / ctx_cd314799fc59. The branch is `agent/claude/in6-flag-literals-review`, whose parent is the project-status revision 8db2b6bf. That revision is preserved unchanged for its independent replay. [[2026-12-01_IN6_Restore_Manifest_Producer_Project_Status_Repair]]

## Field classification

| Field | Documented meaning (README / SQL) | Pre-incident source | Before | Classification |
|---|---|---|---|---|
| `grants[0].can_request`, `can_approve`, `enabled` | Compared with `inv.project_grants` flags (`GRANT_FLAGS_CHANGED`). | S01 `kernelGrants[0]`, already bound in provenance as `grants[0]`. | Literal `true` for all three. A false flag in S01 emitted `true` while the provenance said `false`. | **Mismatch, fixed.** Taken from `grant[0]` and must be a recorded boolean. |
| `projects[0].kernel_enabled` | Compared with `inv.business_projects.enabled` when the project is linked (`KERNEL_LINK_ENABLED_CHANGED`). | S01 `businessProjectLink.enabled`, already bound as the second element of `projects[0].status/kernel_link`. | Literal `true`. | **Mismatch, fixed.** Taken from the link and must be a recorded boolean. |
| `projects[0].kernel_linked` | True means both planes plus a business link (default planes `public` and `inv`). | The S01 `businessProjectLink` record exists, and the producer asserts that S03 lists the project in `inv.projects`. | Literal `true`. | **Constant guarded by evidence.** It is emitted only when the link record exists; otherwise the build stops. |
| `accounts[0].kernel_subject` | An `inv.business_subjects` row exists for the subject and is bound to the user. | Exactly one S01 issuer-qualified mapping, whose subject equals the S12 session subject, which belongs to the S13 user (C04). The producer asserts all of this. | Literal `true`. | **Constant guarded by evidence.** |
| `accounts[0].kernel_enabled` | Compared with `inv.business_subjects.enabled`. | S01 mapping `enabled`; the producer asserts it is `true`. | Literal `true`. | **Constant guarded by evidence.** A false or missing value stops the build (regression `mapping-enabled-false` and `-missing`). It never emits a value that disagrees with the evidence. Deriving `false` instead of stopping would change policy, so it is left as a note. |
| `accounts[0].user_external_subject_recorded` | `false` turns a `public.users.external_subject` difference into HOLD. | Bound to C04: no pre-incident record shows that column. | Literal `false`. | **Intentional constant.** |
| `projects[1].kernel_linked` = false, `planes` = `["inv"]` | A kernel-only project. | S03, bound with a note that no public row or link is recorded. | Literals. | **Intentional constants.** |
| `project_nodes[*].enabled` | Compared with `inv.project_nodes.enabled`. | S10 lists the node, and C02 shows that the route lists only enabled rows. | Literal `true`. | **Constant derived from code semantics** (bound to S10 and C02). |
| `nodes[*].planes` = `["inv"]` | Limits the check to the kernel plane. | The unknowns list says there is no record of public node rows. | Literal. | **Intentional constant.** |
| `tenants[0].kernel` | An `inv` tenant exists. | The read-only S02/S03 kernel reads for the same tenant. | Literal `true`. | **Constant guarded by evidence.** It has no separate provenance binding (LOW). |
| `accounts[0].idp_enabled` | Compared with Keycloak `user_entity.enabled`. If the field is omitted, the SQL defaults to `true`, so omitting it is not neutral. | **None recorded.** The only possible basis is an inference: S14 shows a PKCE S256 token exchange with HTTP 200 at 2026-11-08 04:47 KST, for the S12 session of the same subject. The producer's rule admits only a direct statement or two agreeing sources. | Literal `true`. | **Undecided, unchanged.** |

### The undecided field

The decision on `accounts[0].idp_enabled` belongs to the IdP and custody policy owner, Root. There are two options:

- Accept the inference from a successful login. The producer would then bind S12 and S14 and stop the build when they do not show a successful exchange for the account subject.
- Treat the value as unknown. That needs an explicit HOLD path for `idp_enabled` in `20_idp_acceptance.sql`, which is a change to acceptance policy.

Claude made no change, because either choice is a policy decision.

## Canonical outputs

The real pre-incident values are all `true`, so both outputs rebuild byte-identical:

- `pre-incident-expected-manifest.json`: 331d2aa9…e989.
- The `provenance.json` regenerated at 8db2b6bf: 0e2a4902…fb91. This revision does not change it.

The ordering of the grant keys is preserved.

## Checks

The 52-case regression `test_manifest_evidence_fields.py` builds S01 and S13 in the shape of the real records. It covers:

- the 24 earlier role, account-status and project-status cases;
- false, missing, null, string and integer values for each grant flag and for the link flag;
- all grant flags false;
- a disabled or missing subject mapping;
- every field at a non-control value.

Every emitted case must match in the manifest and in the provenance, and the rest of the manifest must equal the control output.

| Producer | py 3.10.11 | py 3.14.7 |
|---|---|---|
| 8053cef6 (original) | 7/52 | 7/52 |
| 8d27f999 (79d5c963) | 23/52 | 23/52 |
| 3906d3b9 (8db2b6bf) | 31/52 | 31/52 |
| 3eca0abc (this revision) | 52/52 | 52/52 |

At 8db2b6bf the 21 failures are all grant-flag and link-flag cases. When a flag is false, the manifest emits `true` while the provenance records `false`; missing, null and non-boolean values are emitted instead of stopping the build.

`--check` against the committed manifest and the 8db2b6bf provenance passes. `acceptance.test.mjs` passes 40/40 on PGlite 0.3.14.

## Notes for replay

- A synthetic fixture whose S01 `kernelGrants[0]` lacks `can_request`, `can_approve` and `enabled` now stops on its control case. The Kimi R2 fixture generator lacks them; this regression adds them in the real shape.
- The operations copy, live systems and acceptance policy are unchanged.
- Replacing the operations copy still needs the producer and the 8db2b6bf `provenance.json` to be installed together.

## Next owner

- **Codex:** independent replay of this revision.
- **Root:** the `idp_enabled` policy decision.
- **Claude:** on request, the LOW provenance binding for `tenants[0].kernel`, and replacing the operations copy after acceptance.

## Evidence

`Evidence/in6-flag-literals-review/`:

- `build_manifest.py`: sha256 3eca0abcc479f346593d094dcfcad11d609b4783ce6173aad4b7e01ccb520967.
- `build_manifest.patch`: against 3906d3b9.
- `test_manifest_evidence_fields.py`: sha256 003927453771f305f8d1a8a7365f342a7417e95106b250f9ef9e3d4c45b246cc.
- `regression-{orig,v1,v2,v3}-py3.{10,14}.json`
- `acceptance-v3.txt`
