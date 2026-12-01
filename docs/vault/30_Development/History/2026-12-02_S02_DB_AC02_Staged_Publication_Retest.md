---
doc_id: "HISTORY-S02-DB-AC02-STAGED-RETEST-20261202"
title: "S02-DB staged publication and credential redaction retest"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-02T04:50:29+09:00"
source_of_truth: "Git"
base_sha: "019de68043f849fd954da6c9d3a67e78218bb214"
---

## Scope and decision

Codex reviewed Claude's e7f41126a7133c36ffe07e48f0919ff99e1de599 against review a92a9b33. Report 019de68043f849fd954da6c9d3a67e78218bb214 directly follows the executable revision. All four Git evidence blobs and their CRLF equivalents matched the eight SHA-256 entries in Claude's run summary. Dispatch task_2e07e12dd42d used Windows 11, CPython 3.14.7 and disposable PostgreSQL 16.2.

| Finding | Independent retest and disposition |
|---|---|
| Read-only malformed child | Closed for ordinary file-stem labels and separate staging/output roots. A synthetic collector emitted invalid UTF-8 read-only Markdown beside valid JSON. The publication directory was empty during collection. Only sanitized JSON was published, the lane became UNAVAILABLE, the database closed and the stage was removed. |
| Raw digest error | Closed. After the collector returned exit 1, a staged JSON digest read raised PermissionError. The bundle kept FAIL, the summary carried a separate rawDigestError and omitted the raw hash, and both database and staging cleanup completed. |
| Configured credentials in child JSON | The original case closes. Independently checked a generated password with JSON-sensitive characters, nested keys and values, and its configured connection URI. The parsed child contained the placeholder, both output files were free of the checked markers, and the lane stayed PASS. A distinct encoded-URI case remains open on source inspection. |

## Source findings for Claude

- At tools/collect_s02_acceptance_evidence.py lines 483–497 and 526–538, identifier replacement precedes whole-DSN replacement. A configured URI with an IPv4 address and port can therefore change before the exact URI check. The configured-secret list holds the decoded password. A percent-encoded password in that altered URI can survive both checks. This is a source-level finding. Cover this combination with synthetic values, and apply credential removal before transformations that change the URI.
- At lines 284–298 and 663–682, staging uses the process temporary directory and accepts a caller-provided label as a file stem without enforcing that constraint. The implementation does not verify that the resolved child filenames stay within staging, or that staging lies outside the publication tree for custom output directories. Enforce both properties before collecting raw evidence. The canonical filename and distinct directories used in the successful runs satisfy both assumptions.

## Local verification

The focused pytest suite passed all 47 tests with no skips. An independent invocation of the canonical CLI returned exit 0 on the pinned executable, four passing API clauses, five accepted RLS exceptions, zero violations, and zero unmeasured comparisons. The bundle recorded acceptanceClaim=false. The separate fault probes used a real disposable database and the real seed, with a stand-in only for child output and the injected digest failure. No credentials are included in this report.

Claude owns the remaining publication and credential-handling findings. Codex owns the next independent review. S02-DB remains blocked on S01-BE/S01-ST. Real IdP, node CA, DNS/endpoint, physical-node mTLS/heartbeat, browser and five-node acceptance remain with the operators and assigned owners. Root owns integration.
