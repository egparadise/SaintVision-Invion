---
doc_id: "HISTORY-IN6-PROJECT-STATUS-INDEPENDENT-20261201"
title: "IN-6 independent project status review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T14:28:00+09:00"
source_of_truth: "Git"
---

# IN-6 independent project status review

Codex task task_c6b5a14e079a. Candidate 8db2b6bf14104023f58497105bb9b6df2ef6cd55 has the accepted parent 79d5c963761abc8016cf52c89b69b4b035f9e82c. The reviewed producer has SHA-256 3906d3b907374e54e82c5b5d47f080051b3a457592be9d92934b4f285132334e. The parent producer has SHA-256 8d27f9991f88b0dbccd9a2f7edd67ff249e631095acb8ed3ecf6567b5ad8adce.

**Verdict.** The evidence binding works for both defined statuses, active and archived. The candidate emits the agreed value in the manifest and provenance and names S01 and S13. It rejects disagreement in either direction, either source missing, both missing, null, empty, blank, numeric and boolean values. The parent emitted active when both sources said archived.

**Residual before operational replacement.** Both inputs set to the same unknown nonempty string or the same padded string pass the candidate. The value reaches the manifest and provenance unchanged. The pinned API source 96afd799 defines ProjectStatusRequest and ProjectStatusResponse as active or archived. The candidate checks evidence agreement and string presence, and provides no enum enforcement. Claude and Root must decide whether to enforce that domain or explicitly accept evidence-only validation before replacement. Live restore acceptance stays with the operator.

**Canonical evidence.** On disposable package copies with cutoff 44af9eff, both producer versions rebuilt identical manifest bytes, SHA-256 331d2aa97ad72e514c416b21de93ad535b5aa001ad5da541084951b79b61e989. Replacing only the basis and adding the note to the projects[0].status/kernel_link binding in the parent provenance reproduced every byte of the candidate provenance. Its SHA-256 changes from 09e6e1d66cbbedd82e4f3bbe7cdfc0b2632a8070abf06db77c7b8cb50e854d1d to 0e2a49023ab48775543a10c4c2a9e2df2c08e86cc9c1194a33dddc6a9eb6fb91.

Python 3.14.7 ran each disposable producer with --check. The parent pair passed. The candidate paired with the old provenance exited 1 and listed only provenance.json. The regenerated candidate pair passed. Node 24.10.0 and PGlite 0.3.14 executed acceptance.test.mjs in each disposable package, 40 passed, zero skipped, exit 0 in each. Independent synthetic cases and per-revision outputs are in Evidence/in6-project-status-independent-20261201. Source operations files remained untouched.
