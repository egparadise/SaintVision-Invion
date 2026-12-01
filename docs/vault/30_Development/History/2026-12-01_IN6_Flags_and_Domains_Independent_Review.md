---
doc_id: "HISTORY-IN6-FLAGS-DOMAINS-INDEPENDENT-20261201"
title: "IN-6 independent grant, kernel link and status domain review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T14:40:00+09:00"
source_of_truth: "Git"
---

# IN-6 independent grant, kernel link and status domain review

Codex task task_c6b5a14e079a. The review branch starts at 80b2bc080f1b8af13b2984fcb62b43f20b9d28f0. Git parents establish the sequence 8db2b6bf, 7fdea0d2, 80b2bc08. Each producer ran against the same real-shape synthetic S01/S13 documents, with 32 boolean and 19 status cases per revision.

**Flag verdict.** Accept 7fdea0d28fe785dbfb5f27454a6ee735943d0189 for can_request, can_approve, grant enabled and project kernel_enabled. All four fields preserved true and false in both manifest and provenance. All 24 missing or malformed inputs were refused, including integers 0 and 1 and the string false. The parent emitted true on false evidence. 80b2bc08 retained all 32 results.

**Status verdict.** Accept 80b2bc08 for project and account status. The pinned 96afd799 migration blob cff8de79168ae6228040cf0c2e02669aba4bb630 and the offline 0068 schema both constrain projects to active/archived and users to active/suspended/retired. Every valid value propagated to the output and cited evidence. All 14 invalid cases were rejected, including unknown, padded, wrong-domain and non-string values. Both older producers accepted the unknown and padded strings.

**Disposable package evidence.** The 7fdea0d2 producer SHA-256 is 3eca0abcc479f346593d094dcfcad11d609b4783ce6173aad4b7e01ccb520967. The 80b2bc08 producer is ba1f3dbe16c3bb3e7b476b332e5dde004a91ab94830160d98c1b1101ab25f5d2. The manifest matched across all three revisions at 331d2aa97ad72e514c416b21de93ad535b5aa001ad5da541084951b79b61e989. Parent and flag provenance matched at 0e2a49023ab48775543a10c4c2a9e2df2c08e86cc9c1194a33dddc6a9eb6fb91. Adding only the verified C06 record, its two binding references and the updated project note to the old provenance reproduced the final provenance byte for byte at d9e62a952a7ac12eb076a07d469479bce120f1def5500625af8d2a3ed799b561.

Both producers passed paired --check. Pairing the final producer with the preceding provenance exited 1 and identified only provenance.json. Node 24.10.0 and PGlite 0.3.14 ran the acceptance suite on disposable copies, 40/40 on each revision including the preceding 8db2b6bf control. The operational producer and provenance retained their original hashes, 8053cef6 and 09e6e1d6. Replay inputs and observations are in Evidence/in6-flags-domains-independent-20261201.

**Open decisions.** No direct pre-incident IdP-enabled observation was supplied. The account emits true and the acceptance SQL also defaults an omitted value to true. Root owns the choice between a documented expectation and an explicit unknown/HOLD check. An agreed unlisted role is emitted: the stored column is VARCHAR(64) without an enum while the membership write API has a role allowlist. Root and Claude own whether to preserve a historical recorded role or require membership in the current allowlist. Live restoration and operations replacement remain distinct owner actions.
