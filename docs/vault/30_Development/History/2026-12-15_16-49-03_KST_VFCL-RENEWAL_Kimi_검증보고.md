---
doc_id: "HIST-VFCL-RENEWAL-C94A-001"
title: "c94a968c VF-CL attestation 현행화와 격리 후보 재검증"
version: "1.0.1"
status: "review"
author: "Kimi"
created: "2026-12-15T16:49:03+09:00"
updated: "2026-12-15T17:19:56+09:00"
timezone: "Asia/Seoul"
source_of_truth: "Git"
base_sha: "c94a968c14f3779f87d7c164f582cc1b5b1f367c"
implementation_sha: "07288420801c1f070ec1af8cdf32731b38d62c1f"
task_ids: ["S12-BE"]
tags: ["saintvision", "history", "vf-cl", "attestation", "ci", "renewal"]
---

# c94a968c VF-CL attestation 현행화와 격리 후보 재검증

- record_id: HIST-VFCL-RENEWAL-C94A-001
- task_id: task_b29a5622386a / dispatch_id: ctx_6092c2e228a1
- base: `c94a968c14f3779f87d7c164f582cc1b5b1f367c` (`integration/all-agents-unified`)
- evidence candidate: `07288420801c1f070ec1af8cdf32731b38d62c1f`
- branch: `agent/kimi/task-b29a5622386a`
- scope: 세 실패 로그, 정식 exact-head attestation 갱신, 격리 후보 Backend 3.12·3.14·Core 재검증
- 하지 않은 일: 날짜만 수정, 만료 검사 완화, 운영 인수 승격, 공유 브랜치 직접 변경

## 1. 세 검사의 실제 원인

Backend run `49481863779`의 두 job과 Core run `49481864034`는 모두 같은 한 테스트에서 실패했다.

`tests/core/test_check_vf_cl_registry.py::test_the_shipped_registry_agrees_with_this_tree`

| 검사 | 통과한 나머지 | 실패 원인 |
|---|---|---|
| Backend 3.12 | 8647 passed, 75 skipped, 2 deselected | VF-CL-04 artifact가 2026-12-04T07:29:03Z에 만료 |
| Backend 3.14 | 8647 passed, 75 skipped, 2 deselected | 동일 |
| Core | 9005 passed, 46 skipped, 2 deselected | 동일 |

로컬에서도 `python tools/check_vf_cl_registry.py`가 같은 만료 문구와 exit 1을 반환했다. S02-DB PR #425나 다른 제품 테스트 실패가 아니다. 기존 만료 검사는 수정하지 않았다.

## 2. 정식 발급 절차의 선행 검사

`docs/vault/40_Operations/착지_직후_첫_행동_정본.md` §2·§4와 `tools/post_landing_lane_guard.sh`를 사용했다.

| 검사 | 결과 |
|---|---|
| 원격 integration tip == `c94a968c` | PASS |
| 이전 tip `bdac371d`가 ancestor | PASS |
| 작업 트리 clean, HEAD == LAND | PASS |
| 두 SHA가 정확히 40자 lowercase hex | PASS |
| `bash -n tools/post_landing_lane_guard.sh` | PASS |
| `gh attestation verify --help` 사용 가능 | PASS |
| `pytest tests/test_post_landing_lane_guard.py -q` | **24 passed** |

발급에는 GitHub의 기존 workflow_dispatch와 dispatch-only OIDC job을 사용했다. 추가 사람 서명이나 운영 자격증명은 필요하지 않았다.

## 3. 새 exact-head 증빙

- workflow: `.github/workflows/s12-acceptance-evidence.yml`
- run: [49489620860](https://github.com/egparadise/SaintVision-Invion/actions/runs/49489620860)
- correlation_id: `post-landing-vfcl-c94a968c14f3779f87d7c164f582cc1b5b1f367c-20261215T073716Z`
- event / head / ref: `workflow_dispatch` / `c94a968c14f3779f87d7c164f582cc1b5b1f367c` / `refs/heads/integration/all-agents-unified`
- producer와 attestation job: 둘 다 completed/success
- Evidence artifact: `16855371196`, `s12-acceptance-c94a968c14f3779f87d7c164f582cc1b5b1f367c`
- artifact digest: `sha256:1d57f776b7beee0976c9446c6598c2785eafca0664fe843f26cc3f2dc458f5c8`
- 새 만료: `2027-01-14T07:38:00Z`

`select_and_await`가 workflow·head·event·correlation ID가 정확히 하나인 run을 고르고 완료 뒤 상태와 head를 다시 확인했다.

독립 재검증:

```text
python tools/verify_vf_cl_ci_attestation.py ... --expected-head c94a968c... --expected-ref refs/heads/integration/all-agents-unified
status=VERIFIED runId=49489620860 receiptSha256=046e9d4ba3c2017abd95e42b8aa8e37558b91d55a176b0d1414c5b94141c92e2
```

이전 head `fd1530d9...`를 기대값으로 한 음성 대조는 exit 2로 거부됐다. 새 S12 bundle도 `check_s12_acceptance_shape.py --expected-head c94a968c...`를 통과했다. bundle의 17개 항목과 provenance가 현재 head에 결속됐다.

단, S12 bundle의 운영 verdict는 **FAIL**, `acceptanceClaim=false`다. 실제 5 Node·운영 RPO/RTO·사용자 인수 등은 BLOCKED_EXTERNAL 또는 NOT_OBSERVED로 남는다. 이번 갱신은 CI 재도출을 증명할 뿐 운영 인수를 만들지 않는다.

## 4. 격리 후보 변경

반영한 추적 파일:

- `docs/vf-cl-ci-receipts/VF-CL-04.json`: run 49489620860의 새 receipt
- `docs/vf-cl-ci-attestations/VF-CL-04.bundle.json`: 새 Sigstore bundle
- `docs/vf-cl-task-registry.json`: v1.6.6, run/head/artifact/만료와 독립 검증 기록
- `docs/vf-cl-registry-manifest.json`: 같은 run/head의 기대값

로컬 검증:

| 명령 | 결과 |
|---|---|
| `python tools/check_vf_cl_registry.py` | exit 0, 5 cards의 implementation·ciVerified 재도출 통과 |
| `pytest tests/core/test_check_vf_cl_registry.py -q` | **215 passed** |
| `git diff --check` | PASS |

Evidence commit은 `07288420801c1f070ec1af8cdf32731b38d62c1f`다. `agent/kimi/task-b29a5622386a`에만 push했으며 `main`, `integration/all-agents-unified`, `review/codex/final-integration-20261202`는 직접 변경하지 않았다.

## 5. 수정 후보의 Backend·Core

다음 기존 run은 evidence commit `07288420801c1f070ec1af8cdf32731b38d62c1f`에 대한 `workflow_dispatch`다. 중복 실행 없이 완료까지 확인했다.

| 검사 | run | 최종 결과 |
|---|---|---|
| Backend 3.12·3.14 | [49491239076](https://github.com/egparadise/SaintVision-Invion/actions/runs/49491239076) | **completed / success** |
| Core | [49491244767](https://github.com/egparadise/SaintVision-Invion/actions/runs/49491244767) | **completed / success** |

다운로드한 JUnit artifact를 직접 읽은 결과:

- Backend 3.12: tests 8723, skipped 75, failures 0, errors 0 → **8648 passed**.
- Backend 3.14: tests 8723, skipped 75, failures 0, errors 0 → **8648 passed**.
- Core: tests 9052, skipped 46, failures 0, errors 0 → **9006 passed**.

Backend의 mlflow-live도 success다. Core는 Python suite뿐 아니라 Node·Docker·PostgreSQL·Go test·package build·contracts TypeScript 검사와 s01-storage-roundtrip이 모두 success다. 실패가 없으므로 추가 수정이나 재검증 run을 만들지 않았다.

## 6. 남은 경계

- `operationallyAccepted`와 `acceptedCards=0`은 변경하지 않았다.
- 운영 서명·실사용자 인수·5대 PC Evidence는 not_run이다.
- 새 attestation도 2027-01-14에 만료하므로 그 전에 실제 후속 후보에서 같은 정식 절차를 반복해야 한다.
- 독립 reviewer와 공유 브랜치 병합 결정은 coordinator에게 남긴다.

## 7. 보고서 검증과 최종 상태

| 명령 | 결과 |
|---|---|
| `python tools/check_docs.py` | exit 0, 1217 versioned documents와 추적 관계 PASS |
| `python tools/check_ontology.py` | exit 0, RDF·SHACL·query·mirror PASS |
| `git diff --check` | PASS |
| `python tools/sync_obsidian.py --check` | 2251 managed files, 2251 pending exports, 0 conflicts, No writes |

Obsidian `--apply`는 수행하지 않았다. Backend run `49491239076`과 Core run `49491244767`은 exact evidence candidate `07288420801c1f070ec1af8cdf32731b38d62c1f`에서 모두 **completed/success**로 종료했다. 남은 것은 독립 review와 공유 브랜치 병합 결정이며 CI pending은 없다.
