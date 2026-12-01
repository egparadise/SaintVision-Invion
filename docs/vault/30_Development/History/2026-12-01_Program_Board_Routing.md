---
doc_id: "HISTORY-PROGRAM-ROUTING-20261201"
title: "Invion program board and acceptance routing"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T14:48:00+09:00"
source_of_truth: "Git"
---

# Invion program board and acceptance routing

Task task_d033cecd73c8, branch agent/codex/task_d033cecd73c8. The remote integration head and audit base were bdac371d22a32fa208052e2ce7f17a02dee5577f. Main was f9be6b61. Inputs included INDEX-PROGRESS-001 v1.0.389, the twelve acceptance criteria in task-registry v1.0.1, the VF registries on unified, the expanded-scope audit b26531ae and the current Orca run run_18d5f18b48fd. The audit's newer candidate-branch records have separate ancestry.

## First independent assignment

No unowned ready card was found on the checked boards. The original registry assigns every row and has two done, four blocked, 42 planned and zero ready. Across the expanded roadmap, five CX cards belong to Codex, five CL cards to Claude, and six GM cards to Gemini. The earliest independent evidence task is **VF-GM-01**, owned by Gemini with Codex review. The roadmap dependency is the mock API contract. The shell and its existing mock-based test are already on unified at apps/web/src/features/desktop/DesktopShell.tsx and apps/web/tests/desktop-shell-a11y.test.tsx. Gemini can inventory all six GM cards and bind VF-GM-01 to exact-revision responsive and accessibility results first. The audit identified the missing machine registry, and neither unified nor the two frontend PR heads contains one. This assignment requires no rollout, signing authority or pending frontend merge. User-device and operational acceptance remain separate. VF-07 Cell/Federation is explicitly Later and needs an approved card or scope decision.

## Original program

AC-01 through AC-12 all have outcome rows. S01-FE and S01-DB are formally done. The November 18 audit measured implementation maturity at 3475/4800 on 59f0a3c2. Formal completion remains 2/48; the historical expanded audit recorded 0/16 operational cards and 0/7 outcomes. The three registry files have no changes between 59f0a3c2 and bdac371d. Independent test and PR receipts since that measurement apply only to their stated scopes.

| Scope | Evidence or decision needed | Owner for next action |
| --- | --- | --- |
| S01–S02, contracts, identity and storage | S01-BE awaits U2/U3/U4 and S01-ST awaits U1/U5/U6. Supply approved identity/CA configuration, node resource and folder values and an operational storage round trip with integrity and cleanup evidence. S02 registration and browser login depend on these inputs. | User/operator supplies values; Codex owns the S01 blocked cards; Claude and Gemini own the downstream service and browser paths. |
| S03–S07, workspace, governance, scheduling and recovery | The acceptance criteria require authorized workspace execution and cleanup, approval/retry integrity, a 50-way reservation measurement, checkpoint/restore hash evidence and measured node-loss recovery. Three of the historical 50-point rows still require real transfer/mount, locality and failure-domain replica bytes. | Original sprint owners and operator; preserve per-row evidence and the preceding sprint dependencies. |
| S08–S10, build, agents, models and lineage | Approved real runtime/GPU and off-site backup evidence; bounded agent evaluation (100 prompts and 30 coding tasks); real provider identities, evaluation and approved model-deployment lineage. | Codex owns S08-BE and S09-BE; Claude owns S10-BE and its DB/storage contracts; operator controls live credentials and execution approval. |
| S11–S12, quality and release | Intranet long soak, user-device accessibility, real PITR and measured RPO/RTO, storage fault evidence, upgrade/rollback and user signoff. The proposed S12-BE score increase depended on branch d47630d7. It is not an ancestor of bdac371d, and the nominated deployment and regression paths show no changes between the prior measured unified revision and bdac371d. Keep the existing S12-BE score pending integrated, row-specific evidence. | Codex owns S12-BE binding review, Claude reviews; operator owns the live measurements and final acceptance. |

## Current decision queue

PR 416 at 2aa76a68 has independent E1 acceptance and hosted verification. PR 418 at ac9f086d is the reviewed unified frontend prerequisite; PR 417 at 4498fea6 has fixture-scope approval on its original base. Root owns integration ordering and exact combined verification. The four A1 changes have separate accepted source heads and hosted evidence at 0f2dcd4d. Strict readback and custody HOLD remain in force pending authenticated signer evidence and an adjudication decision.

IN-6 review evidence 7ff504cd accepts the flag and status-domain repairs on disposable packages. Operator selection of the deployed DB, actual restore acceptance, IdP-enabled evidence or explicit unknown handling, and historical role-code policy are separate gates. These decisions do not block the Gemini registry/evidence task. This routing report changes no product code, registry status or reviewed branch.
