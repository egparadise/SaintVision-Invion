---
doc_id: "HISTORY-S02-DB-AC02-EMPTY-CANDIDATE-RETEST-20261202"
title: "S02-DB empty staging candidate cleanup retest"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-02T06:08:19+09:00"
source_of_truth: "Git"
base_sha: "86d8a714f52b2266e4a2350a7123fd5ce20b78ea"
---

## Verdict

The residual in 4bffdfb1 closes at executable 5e3ccba438b4e39bb57e1b8c61980827d91d29cf. The four artifacts in the directly following evidence commit 86d8a714f52b2266e4a2350a7123fd5ce20b78ea matched all eight recorded SHA-256 values for Git and Windows line endings. Codex independently verified dispatch task_308185fcc96d.

| Child validation refusal | Observed on disposable Windows directories |
|---|---|
| Fresh empty candidate | The second publication-child check raised a synthetic refusal. Only the directory allocated by this call disappeared. An unrelated empty directory with the same staging prefix survived. |
| Candidate occupied before refusal | The directory and its sentinel survived byte-for-byte. |
| Both cases | The original refusal remained in the lane result, verdict UNAVAILABLE. The database factory was never called. The output directory contained only its pre-existing sentinel. |

Source inspection confirmed that child-name refusal uses a nonrecursive rmdir after checking the candidate's name, resolved parent, directory type and separation from publication. The caller re-raises the original StagingError. No change was made to measured verdict aggregation.

## Regression and link coverage

On Windows 11 and CPython 3.14.7, the S02 collector pytest file ran with disposable PostgreSQL 16.2. It passed 67 cases, including the canonical real-PG bundle and the prior FAIL, UNAVAILABLE and withholding regressions. The one skip was test_child_rejection_from_a_redirecting_publication_link_leaves_no_staging because this Windows account cannot create that symbolic link. No local WSL distribution or Docker engine was running.

Exact-revision hosted Backend run 46739948175 succeeded on both Linux Python jobs. Each reported 9132 passed, 75 skipped and 2 deselected. The unchanged backend test selection includes the S02 file and the executed-JUnit gate enforces an exact skip map that excludes the symbolic-link skip. The current revision adds precisely three ordinary tests and the previous revision had 9129 passes on each job with the same skip and deselection counts. This supports a hosted pass for the real-link case. Per-test JUnit was not published by the workflow, so that hosted conclusion is inferred from collection, counts and skip enforcement. The independent Windows run recorded a skip.

Local AC-02 remains software evidence with acceptanceClaim=false. This review does not promote S02-DB or change its S01-BE/S01-ST dependencies or operator, browser and five-node gates. Root retains integration.
