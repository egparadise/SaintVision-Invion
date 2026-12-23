---
doc_id: "HIST-20261201-VFGM04-GEMINI"
title: "VF-GM-04 Model Studio Shard/Replica State and Import/Repair/Run Workbench Evidence"
version: "1.0.0"
status: "proposed"
author: "Gemini"
created: "2026-12-01T23:10:00+09:00"
updated: "2026-12-01T23:58:00+09:00"
source_of_truth: "Git"
---

# VF-GM-04 Model Studio Shard/Replica State & Import/Repair/Run Workbench Evidence

## 1. 작업 개요 및 기준선
- **카드 / 담당**: `VF-GM-04` ("Model Studio and shard/replica state") · Owner: `Gemini` · Reviewer: `Codex`
- **선행 의존성 확인**:
  - `VF-GM-01` (PR #419 `387a3599`, Codex 검토 종결)
  - `VF-CL-03` ("Model registry, lineage and import adapter" — `integration/all-agents-unified` `bdac371d` 기준 `implemented/locallyVerified/ciVerified/independentlyReviewed: true`, `blockers: []`)
- **로드맵 합격 증거 기준**: `import/repair/run journey E2E` (`ROADMAP-VIRTUAL-COMPUTER-001@1.0.0`)
- **통합 베이스**: `origin/integration/all-agents-unified` @ `bdac371d22a32fa208052e2ce7f17a02dee5577f`
- **작업 브랜치**: `agent/gemini/vf-gm-04-model-studio-shard-replica`
- **구현 커밋 (Commit A / A2)**:
  - 초기 구현 (Commit A): `777539dbcce0d526db5cb86da00c676ce6985731`
  - Codex 독립 리뷰 `7278c60e` 4건 조치 (Commit A2): `9baf20276f290cbea36de0adc787e76c36156c98`
- **보존된 선행 리뷰 PR 헤드 (무변경 확인)**:
  - PR #419 (`VF-GM-01`): `387a359995e86176ffaf7e4fdc2b90914906b414`
  - PR #420 (`VF-GM-02`): `b289c365c2e230d7fc88be56ad0b7a45abb40561`
  - PR #421 (Portal Header): `3eaa058013344cd60e3345c9110c07f49e374280`
  - PR #422 (`VF-GM-03`): `30569cab1dde6aeaab4eec7e8679de580a8d85d9`

## 2. 구현 변경 요약 (선행 PR과 0-충돌 범위 분리)
- `apps/web/src/shared/api/modelExecutionObservation.ts`:
  - 커널 `GET /v1/projects/{project}/models/{modelId}/versions/{version}/execution-manifest` (`ModelExecutionManifestObservation`) 및 비즈니스 `GET /v1/projects/{project}/storage/replica-repair-plan` (`ReplicaRepairPlanResponse`)에 대한 fail-closed 런타임 계약 검증기(`executionAuthorized === false`, `requiresExecutionRevalidation === true`, `materialisable === (readyNodes.length >= 1)`, `repairPerformed === false`) 구현.
  - 원시 바이너리 바이트(`ArrayBuffer -> Uint8Array`) SHA-256 계산기(`computeBinarySha256Hex`) 및 `ApiError`/`ProblemDetails` 추출·포매터 구현.
- `apps/web/src/features/desktop/ModelStudioFabricWorkbench.tsx`:
  - **샤드·복제본 관측 탭**: `ModelExecutionManifestObservation` 조회, `observedAt` 표출, 비권한 고지(`executionAuthorized: false`), 샤드별 `locationId`/`locationVersion`/`readyNodes` 및 `materialisable` 상태 표시, `503` 오류 `role="alert"` 및 재시도 복구, 오류 시 이전 상태 fail-closed 소거.
  - **복제본 복구 계획 탭**: `ReplicaRepairPlanResponse` 조회, 읽기 전용 계획 고지(`repairPerformed: false`), `healthy`/`underReplicated`/`atRisk`/`unreplicated` 요약 및 위치별 `deficit`/`sourceNodes`/`unusable` 표출, 빈 정상 상태 및 `503` 재시도 복구.
  - **등록·검증·핀·릴리스 탭 (VF-CL-03)**: 원시 바이너리 파일 SHA-256 자동 계산 -> `POST /versions`(초안 등록), `POST /verify`(커널 계측 `mvm_...`), `POST /retention-pin`, `POST /release`. 전 단계 pre-commit 일시 오류 시 동일 `Idempotency-Key` 재사용, 입력 변경 시 키 회전, post-commit 미변경 재제출 시 중복 `POST` 클라이언트 차단 및 `role="status"` 안내.
  - **실행 재시도 준비 탭 (Run Journey)**: `POST /v1/projects/{project}/runs/{parent}/model-retries` (`prepareModelRetry` + `formatModelRetryProblem`), `409 MODEL-0003` 정직 오류 표출, `requiresFrozenInputAndApproval: true` 고지 및 post-commit 중복 `POST` 차단.
  - ACC-09 전역 `var(--color-border-subtle)` exact ratchet(`458/31`) 및 색상 리터럴 0건 준수.
- `apps/web/src/features/desktop/ModelStudioView.tsx`:
  - `<ModelStudioFabricWorkbench>` 마운트 및 390px 반응형 `boxSizing`/`maxWidth`/`minWidth`/`flexWrap`/`overflowWrap` 보강 (ACC-09 Card 226 exact style counts `83/21/39/18/39/26/26` 및 `test_desktop_browser.py` 단일 `role="alert"` 계약 100% 보존).
- `apps/web/tests/vf-gm-04-model-studio-shard-replica.test.tsx`: 7개 단위/회귀 테스트.
- `tools/verify_vf_gm_04_model_studio_browser.py`: 실제 제품 진입점(`index.html -> main.tsx -> App.tsx -> DesktopShell -> Model Studio`) Chromium 검증기 (19개 Draft 2020-12 JSON Schema 실시간 검증).

## 3. 검증 결과 (실측)
- **단위·계약·빌드 게이트**:
  - `npx vitest run tests/vf-gm-04-model-studio-shard-replica.test.tsx tests/acc09-contrast-tokens.test.tsx tests/fixture-problem-codes-integrity.test.ts tests/model-studio-dom.test.tsx tests/fabric-observation.test.tsx tests/model-registry-business-routes.test.tsx`: **6 files, 116 passed (exit 0)**
  - `npm run lint` (`eslint . --max-warnings 0`): **PASS (exit 0)**
  - `npm run contracts:check`: **PASS (41 API response types, exit 0)**
  - `npx tsc -b` & `npm run build`: **PASS (0 type errors, 299 modules, exit 0)**
  - `python -m pytest -p no:typeguard tests/test_route_coverage.py`: **41 passed (exit 0)**
  - `python tools/check_frontend_integrity.py`: **PASS (96 files, 0 violations, exit 0)**
  - `python tools/check_contract_bindings.py`: **PASS (57 fixtures, 21 bound types, exit 0)**
- **실제 Chromium 제품 진입점 검증 (합성 계약 픽스처 · `mockContractOnly: true`)**:
  - **Standalone Clean Receipt (`777539db`)**: `docs/vault/30_Development/Evidence/vf-gm-04/vf-gm-04-model-studio-evidence.json`
    - `cleanCheckout: true`, 19개 Draft 2020-12 스키마 검증 통과, `ff008041` -> `b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638`, Dark `minRatio: 6.44` / Light `minRatio: 4.58` (52개 요소, 실패 0), `rootOverflowPx: 0` / `workbenchOverflowPx: 0`, `pageErrors: []`, `unexpectedConsoleErrors: []`.
  - **5-PR Combined 390px Receipt (`PR #419 387a3599 + PR #420 b289c365 + PR #421 3eaa0580 + PR #422 30569cab + VF-GM-04 777539db`)**: `docs/vault/30_Development/Evidence/vf-gm-04/vf-gm-04-combined-pr419-pr420-pr421-pr422-390px-evidence.json`
    - 5개 PR 병합 충돌 0건, `--require-mobile-desktop-window-fit` 통과 (`390x844`에서 `docScrollWidth: 390`, `windowRect: 16..374`, `rootRect: 17..373`, `rootOverflowPx: 0`, `workbenchOverflowPx: 0`).

## 4. Codex 독립 리뷰 `7278c60e` 4건 조치 및 재검증 (`9baf2027`)
- **Finding 1 (문자 단위 타이핑 전파 오류)**: `ModelStudioView.tsx`가 조회 확정 결과(`result?.modelId ?? ''`, `result?.version ?? ''`)만 워크벤치로 전달하도록 수정하고, `ModelStudioFabricWorkbench.tsx`에 사용자 수동 오버라이드 추적 ref(`*DirtyRef`)를 도입하여 문자 단위 입력 시 `'m'`/`'2'`로 고정되지 않고 조회 확정 전체 식별자(`mdl_01JVFGM0400000000000000001`, `2.1.0`)가 manifest/registry 입력과 `/execution-manifest` 요청 URL에 정확히 반영되며 수동 오버라이드도 보호됨을 단위(`[7278c60e-F1]`) 및 Chromium `press_sequentially` 여정으로 실측 검증.
- **Finding 2 (버전 전환 시 영수증 잔존 및 지연 응답 레이스)**: `ModelStudioFabricWorkbench.tsx`에 `resetRegistryReceiptsForTargetChange()`·`registryTargetSeqRef`·`registryControllerRef(AbortController)` 및 `modelId@version` 스코프 가드를 추가하여 대상 모델/버전 변경(`2.1.0 -> 2.2.0`) 시 4종 영수증/안내를 즉시 소거하고 이전 버전(`2.1.1`)의 지연 응답이 `2.2.0` 상태를 재오염하지 않음을 단위(`[7278c60e-F2]`) 및 Chromium으로 검증.
- **Finding 3 (복구 계획 픽스처의 VF-CL-04 서비스 분류 모순)**: `tools/verify_vf_gm_04_model_studio_browser.py`가 `saintvision.services.replica_repair._classify`를 직접 임포트하여 4개 위치(`locations: 4` = `healthy: 1` + `underReplicated: 1`(1 ready + 1 stale) + `atRisk: 1`(0 ready + 1 corrupt) + `unreplicated: 1`(0 사본))로 일관 생성하도록 정렬하고, `isReplicaRepairPlanResponse`에도 합계 및 분류 불변식 fail-closed 검증을 추가.
- **Finding 4 (릴리스 목의 라이선스 불일치 미거부)**: `tools/verify_vf_gm_04_model_studio_browser.py`가 `saintvision.adapters.model_import.compare_declaration`을 직접 호출하도록 수정하고, 분류 불일치(`differs:classification`)와 **라이선스 단독 불일치**(`different-license` + `restricted` -> `409 GRAPH-0002`, `differs:licensePolicy`) 후 정확 일치(`internal-medical-v1` + `restricted` -> `200 released`, 서로 다른 3개 `Idempotency-Key`)를 단위(`[7278c60e-F4]`) 및 Chromium으로 검증.
- **갱신된 검증 결과 (`9baf2027`, verifier SHA-256 `2bcfc163e7b30384841a449bf40388bfecefcbf130987380f7b631b9b5f6e50f`)**:
  - 로컬 게이트: Vitest **6 files / 119 passed** (`vf-gm-04-model-studio-shard-replica.test.tsx` 10/10, ACC-09 `458/31` & `83/21/39/18/39/26/26`), `eslint --max-warnings 0`, `contracts:check` (41 types), `tsc -b`, `vite build`, `pytest tests/test_route_coverage.py` (41/41), `check_frontend_integrity.py` (0 violations), `check_contract_bindings.py` 모두 PASS.
  - Standalone Clean Receipt (`9baf2027`, `cleanCheckout: true`): 19개 Draft 2020-12 스키마 검증, Dark `minRatio: 6.44` / Light `minRatio: 4.58`, `rootOverflowPx: 0` / `workbenchOverflowPx: 0` (`1280x800`, `1440x900`, `390x844`).
  - 5-PR Combined 390px Receipt (`136ccac2`, `PR #419 387a3599 + PR #420 b289c365 + PR #421 3eaa0580 + PR #422 30569cab + VF-GM-04 9baf2027`, `cleanCheckout: true`, `--require-mobile-desktop-window-fit`): 0 충돌, `docScrollWidth: 390`, `windowRect: 16..374`, `rootRect: 17..373`, `workbenchRect: 33..357`, `rootOverflowPx: 0`, `workbenchOverflowPx: 0`.
- **정확한 레이아웃 의존성**:
  - Standalone PR #423(`bdac371d` 베이스)은 내부 `ModelStudioView`/`ModelStudioFabricWorkbench` 가로 오버플로가 0px(`rootOverflowPx: 0`, `workbenchOverflowPx: 0`)이지만, `bdac371d`의 `DesktopShell` 창 좌표가 `left: 120`으로 고정되어 있어 `390x844`에서 외부 창 프레임은 `x=120..478`에 위치한다.
  - `390x844` 전체 모바일 창 적합(`docScrollWidth: 390`, `windowRect: 16..374`)은 **PR #419 (`387a3599`, `VF-GM-01` `DesktopShell.tsx` + `desktopLayout.ts` `fitDesktopWindowToViewport`)** 및 **PR #421 (`3eaa0580`, `Header.tsx` 390px 오버플로 수정)**에 의존하며, PR #420 (`b289c365`)·PR #422 (`30569cab`)와 0-충돌로 결합된다.

## 5. 정직성 경계 및 잔여 실운영 인수 항목
- 본 증거는 `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`인 합성 계약 검증입니다.
- **잔여 실운영 인수 항목**:
  1. 실제 내부망 PostgreSQL·제어 평면 커널·비즈니스 API 및 멀티노드 GPU 클러스터 상에서의 실서버 `execution-manifest` / `replica-repair-plan` / VF-CL-03 `register -> verify -> retention-pin -> release` / `model-retries` end-to-end 운영 인수.
  2. 실노드 런타임(VF-CX-03/04) 기반 바이트 전송 복구 실행 및 모델 가중치 실파일 샤드 배치 검증.
  3. Codex 독립 리뷰 완료 및 PR 통합 결정(PR #419/#420/#421/#422 포함).
