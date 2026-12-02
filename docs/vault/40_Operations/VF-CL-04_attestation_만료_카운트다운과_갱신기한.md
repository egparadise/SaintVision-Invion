---
doc_id: "OPS-VF-CL-04-EXPIRY-COUNTDOWN"
title: "VF-CL-04 Attestation 만료 카운트다운과 갱신 기한 (Refresh-By)"
version: "1.0.0"
status: "review"
author: "Gemini"
reviewer: "Claude"
audience: "operator"
updated: "2026-12-02T16:31:00+09:00"
timezone: "Asia/Seoul"
source_of_truth: "Git"
base_sha: "0cfbe3d2f266775ec5e805064cfb0ad21982f4db"
task_ids: ["S12-BE"]
tags: ["operations", "vf-cl", "attestation", "expiry", "countdown", "refresh-by", "read-only"]
---

# VF-CL-04 Attestation 만료 카운트다운과 갱신 기한

## 1. 목적과 경계

`VF-CL-04`의 `ciVerified: true` 주장은 GitHub Actions S12 evidence artifact가 살아 있는 동안만 독립 재검증이 가능하다. artifact 보존 기간(30일)이 지나면 `tools/check_vf_cl_registry.py`와 `tests/core/test_check_vf_cl_registry.py`가 실패(`expiresAt <= now`)하여 모든 후속 브랜치의 hosted Core lane이 차단된다.

이 문서는 **정본 레지스트리 데이터에서 읽기 전용(read-only) 만료 카운트다운을 조회하는 방법**과 **현재 커밋(`0cfbe3d2`) 기준 갱신 기한(refresh-by date)**을 기록한다.

- **읽기 전용 도구**: `tools/vf_cl_expiry_countdown.py`는 정본 파일을 읽기만 하며 어떠한 파일도 생성·수정·삭제하지 않는다.
- **만료 강제 보존**: `tools/check_vf_cl_registry.py`와 `tools/verify_vf_cl_ci_attestation.py`는 단 한 줄도 완화하거나 변경하지 않았다. `expiresAt <= now` 거부 경계와 Sigstore 서명 검증은 그대로 유지된다.
- **운영 인수 비승격**: 이 카운트다운은 `VF-CL-04`의 hosted CI 증적 유효 기간만 관측한다. `operationallyAccepted`는 `false`(`acceptedCards: 0/5`)로 유지되며 48-task 점수를 올리지 않는다.

## 2. 현재 정본 기준 갱신 기한 (`0cfbe3d2`, registry `1.6.6`)

아래 값은 정본 `docs/vf-cl-task-registry.json`, `docs/vf-cl-registry-manifest.json`, `docs/vf-cl-ci-receipts/VF-CL-04.json`, `docs/vf-cl-ci-attestations/VF-CL-04.bundle.json`에서 직접 읽은 값이다. 이후 정식 4-파일 로테이션이 착지되면 도구 실행 결과가 최신 정본의 만료·갱신 시각을 자동으로 반영한다.

| 항목 | 값 (UTC) | 값 (KST, Asia/Seoul) | 출처 |
| :--- | :--- | :--- | :--- |
| 카드 / 레지스트리 버전 | `VF-CL-04` / `1.6.6` | — | `docs/vf-cl-task-registry.json` |
| Authoritative Run / Head | Run `46819299476` / `bdac371d22a32fa208052e2ce7f17a02dee5577f` | `refs/heads/integration/all-agents-unified` | `docs/vf-cl-ci-receipts/VF-CL-04.json` |
| Evidence Artifact | `15575800051` (`s12-acceptance-bdac371d22a32fa208052e2ce7f17a02dee5577f`) | — | `docs/vf-cl-ci-receipts/VF-CL-04.json` |
| Artifact 생성 시각 (`createdAt`) | `2026-12-02T05:45:05Z` | `2026-12-02T14:45:05+09:00` | `docs/vf-cl-ci-receipts/VF-CL-04.json` |
| **갱신 기한 (`refreshBy`, 만료 7일 전)** | **`2026-12-25T05:45:04Z`** | **`2026-12-25T14:45:04+09:00`** | `tools/vf_cl_expiry_countdown.py` (`DEFAULT_REFRESH_LEAD_DAYS=7`) |
| **Artifact 만료 시각 (`expiresAt`, hard cutoff)** | **`2027-01-01T05:45:04Z`** | **`2027-01-01T14:45:04+09:00`** | `docs/vf-cl-task-registry.json` · `docs/vf-cl-ci-receipts/VF-CL-04.json` |

> [!IMPORTANT]
> **갱신 기한(Refresh-By Date): `2026-12-25T05:45:04Z` (`2026-12-25 14:45:04 KST`) 이전**에 새 S12 `workflow_dispatch` attestation 실행과 4-파일 재결속을 완료해야 한다. 만료일(`2027-01-01`)이 연말·신정 연휴와 겹치므로 기본 리드 창은 만료 7일(604,800초) 전으로 고정한다.

## 3. 읽기 전용 카운트다운 실행 방법

```bash
# 기본 읽기 전용 텍스트 출력 (Windows CP949 호환 ASCII)
python tools/vf_cl_expiry_countdown.py

# 기계 판독용 JSON 출력
python tools/vf_cl_expiry_countdown.py --json

# 특정 시각(UTC 또는 +09:00 등 명시 오프셋) 기준 경계 시뮬레이션
python tools/vf_cl_expiry_countdown.py --now 2026-12-25T14:45:04+09:00 --json

# 갱신 창 진입(refresh-due) 시에도 비정상 종료 코드(1)로 알람 수신
python tools/vf_cl_expiry_countdown.py --fail-on-refresh-due
```

### 상태 전이와 시계 경계 (`tools/check_vf_cl_registry.py`와 1:1 일치)

| 조건 (UTC 기준) | `status` | `expired` | `refreshDue` | 기본 exit code | `tools/check_vf_cl_registry.py` 판정 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `now < refreshBy` | `ok` | `false` | `false` | `0` | 통과 (`expiresAt > now`) |
| `refreshBy <= now < expiresAt` | `refresh-due` | `false` | `true` | `0` (`--fail-on-refresh-due` 시 `1`) | 통과 (`expiresAt > now`) |
| `now >= expiresAt` (**정확히 같은 시각 포함**) | `expired` | `true` | `true` | **`1`** | **거부 (`expiresAt <= now`, exit `1`)** |
| 레지스트리·매니페스트·영수증 불일치, 중복 JSON 키, 비-UTC 시각, 누락/빈 번들, 잘못된 `--now` | fail-closed | — | — | **`2`** | unusable / drift 거부 |

## 4. 갱신 절차 및 역할 분담

`refresh-due` 창(`2026-12-25T05:45:04Z` / `14:45:04 KST`) 진입 전후의 갱신은 기존 착지 직후 절차([[착지_직후_첫_행동_정본]] §4)와 `0cfbe3d2`의 4-파일 재결속 형식을 그대로 따른다.

1. **Codex (dispatch & 1차 서명 검증)**:
   - 최신 `refs/heads/integration/all-agents-unified` 정본 head에서 `.github/workflows/s12-acceptance-evidence.yml`을 `workflow_dispatch`로 실행한다.
   - 생성된 `VF-CL-04.json` 영수증과 `VF-CL-04.bundle.json` Sigstore 번들을 내려받아 `tools/verify_vf_cl_ci_attestation.py`로 `VERIFIED`와 음성 대조군(잘못된 head·ref·변조 영수증 exit 2)을 확인한다.
2. **Claude (4-파일 재결속 & 게이트 확인)**:
   - `docs/vf-cl-ci-receipts/VF-CL-04.json`과 `docs/vf-cl-ci-attestations/VF-CL-04.bundle.json`을 바이트 단위로 교체한다.
   - `docs/vf-cl-registry-manifest.json`의 `headSha`(필요 시 `headRef`)와 `docs/vf-cl-task-registry.json`의 `ciVerifiedAttestation`(`runId`, `headSha`, `headRef`, `evidenceArtifact.{id, digest, expiresAt}`) 및 `version`을 갱신한다.
   - `python tools/check_vf_cl_registry.py`, `python tools/vf_cl_expiry_countdown.py`, `pytest tests/core/test_check_vf_cl_registry.py tests/core/test_vf_cl_expiry_countdown.py`가 모두 exit 0인지 확인한 뒤 이 문서의 §2 표를 새 만료·갱신 기한으로 갱신한다.

## 5. 검증 증거 (자동 시험)

- `tests/core/test_vf_cl_expiry_countdown.py`:
  - 정본 파일 4종(레지스트리·매니페스트·영수증·번들)의 실행 전후 SHA-256 동일성(읽기 전용 보장)
  - 생성 시각, `refreshBy - 1s`, `refreshBy - 1us`, `refreshBy`, `expiresAt - 1s`, `expiresAt - 1us`, 정확한 `expiresAt`, `expiresAt + 1us`, `expiresAt + 1s`, KST(`+09:00`)·EST(`-05:00`) 동등 시계 경계
  - 잘못된 시계 문자열, 음수/불리언 lead days, 중복 JSON 키, 레지스트리-영수증 만료 drift, 변조 영수증 digest, 비-UTC 만료, 역전된 보존 창, 빈/누락 번들, 경로 탈출 fail-closed 거부
  - `tools/check_vf_cl_registry.py`의 `ci_attestation_findings` 및 `ci_run_findings`가 `expiresAt - 1s` 통과 / `expiresAt`·`expiresAt + 1s` 거부(`expiresAt <= now`)를 그대로 유지함을 직접 대조 검증
