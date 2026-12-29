---
doc_id: "HIST-VF-GM-03-20261201-001"
title: "VF-GM-03 File Explorer 및 inv:// 업로드·버전·오류·부분 실패 UX 구현 및 실브라우저 검증 보고"
version: "1.2.0"
status: "proposed"
author: "Gemini"
updated: "2026-12-01T22:16:00+09:00"
source_of_truth: "Git"
---

# VF-GM-03 File Explorer 및 `inv://` 업로드·버전·오류·부분 실패 UX 구현 및 실브라우저 검증 보고

## 1. 카드 선택 및 선행 조건 확인

- **대상 카드**: `VF-GM-03` (`File Explorer and inv:// UX`, owner `Gemini`, reviewer `Codex`, 합격 증거 `upload/version/error/partial failure E2E`).
- **선행 조건 실측**:
  - `VF-GM-01`: PR #419 (`387a3599`) Codex 검토 종결 (`c18445d5`, 헤드 원형 보존).
  - `VF-CL-01`: `docs/vf-cl-task-registry.json` v1.6.5 기준 `implemented: true`, `locallyVerified: true`, `ciVerified: true`, `independentlyReviewed: true`, `blockers: []`로 `integration/all-agents-unified` (`bdac371d`)에 반영 완료.
- **브랜치 격리**: `origin/integration/all-agents-unified` (`bdac371d22a32fa208052e2ce7f17a02dee5577f`)에서 별도 리뷰 브랜치 `agent/gemini/vf-gm-03-file-explorer-inv-ux`를 분기해 PR #419 (`387a3599`), PR #420 (`b289c365`), PR #421 (`3eaa0580`)과 수정 파일이 겹치지 않도록 분리했다.

## 2. 구현 내용 (Commit A: `05f034b6a10e3b73db0f26a165dd26d448721aaa`)

1. **`apps/web/src/shared/api/fabricObservation.ts`**:
   - 기존 테넌트 조회 API(`locations`, `resolve`, `replicas`, `model`) 계약을 그대로 유지하면서, VF-CL-01(카드 253) 정본 프로젝트 범위 경로 `GET/POST /v1/projects/{projectId}/storage/locations`, `GET /v1/projects/{projectId}/storage/locations/resolve`, `GET /v1/projects/{projectId}/storage/locations/replica-status`, `GET /v1/storage/contributions` 호출기를 추가했다.
   - `buildProjectDataLocationPayload`로 `contracts/project-data-location-request.schema.json`의 `kind`별 `oneOf` 필드 규칙(`model`/`dataset`, `workspace`, `artifact`)과 `projectId` 본문 배제를 강제했다.
   - `formatStorageProblemMessage`로 RFC 9457 `ProblemDetails`의 `status`·`code`·`detail`을 손실 없이 UI 경고로 전달한다.
2. **`apps/web/src/features/desktop/InvCatalogueUploadPanel.tsx`**:
   - 로컬 파일 선택기(`<input type="file">`)로 경로·바이트 크기·클라이언트 미리보기 SHA-256을 채우고 활성 기여 폴더(`GET /v1/storage/contributions`)에 `inv://` 버전 항목을 등록(`POST /v1/projects/{projectId}/storage/locations`)하는 UI를 구현했다.
   - 동일 페이로드 일시 장애(`503`) 재시도 시 동일 `Idempotency-Key`를 재사용하고, 입력 변경 또는 `201` 등록 확정 후 키를 회전시킨다.
   - `409 GRAPH-0002`(중복 URI), `403 AUTH-0030`(권한 거부), `503` 오류를 `role="alert"`로 표출하고, `201` 등록 후 목록 새로고침이 실패하는 부분 실패 시에도 등록 접수 영수증과 신규 항목을 보존하면서 `role="alert"` 부분 실패 경고를 병행 표출한다.
3. **`apps/web/src/features/desktop/InvFileExplorer.tsx`**:
   - 프로젝트 컨텍스트가 존재할 때 프로젝트 범위 카탈로그·유형 필터(`all`/`dataset`/`model`/`workspace`/`artifact`)·버전 배지(`v1.0.0`, `v2.0.0`)·업로드 패널을 연결했다(미지정 단독 렌더 하위 호환 유지).
   - **부분 실패 보존 및 복구**: URI `resolve` 성공 후 `replica-status` 조회 실패 시 해석된 메타데이터(`uri`, `byteSize`, `checksumSha256`)를 버리지 않고 유지하며 가짜 복제본 수치를 생성하지 않은 채 `role="alert"` 경고(`inv-replica-partial-error`)와 단건 재조회 버튼(`inv-replica-retry-btn`)을 제공한다.
   - **반응형·키보드 접근성**: `boxSizing: 'border-box'`, `flexWrap: 'wrap'`, `repeat(auto-fit, minmax(min(100%, 260px), 1fr))` 분할 그리드, `overflowWrap: 'anywhere'` 적용으로 390px 창 내부 가로 넘침 0px를 달성하고, 파일 행에 `role="button"`, `tabIndex={0}`, `aria-pressed`, `Enter`/`Space` 키보드 선택을 부여했다.
   - **ACC-09 래칫 보존**: 색상 리터럴 0건, 전역 `var(--color-border-subtle)` `458 / 31` 래칫 100% 보존.

## 3. 실측 검증 결과 (최종 구현 Commit A2: `a6a06506b52138a73354ca800e1b5757092fc900`, 기반 `05f034b6`)

- **호스티드 `desktop-browser` CI 정합 보정 (`a6a06506`)**: `tests/integration/test_desktop_browser.py`의 `test_browser_real_catalogue_owner_scope_and_revocation`이 `401` 위조 토큰 조회 실패 시 `'저장소 조회에 실패'` 한국어 문구를 검증함에 따라, `InvFileExplorer.tsx`의 목록·URI 해석·페이지네이션 오류 메시지에 정본 한국어 접두사(`저장소 조회에 실패했습니다.` / `파일을 조회할 수 없습니다.` / `다음 목록 조회에 실패했습니다.`)와 RFC 9457 `ProblemDetails` 상세(`[status code] detail`)를 함께 보존하고 단위 회귀를 추가했다.

| 검증 항목 | 명령 | 결과 | 핵심 수치 |
| --- | --- | --- | --- |
| 웹 Lint / 계약 / 타입 / 빌드 | `cd apps/web && npm run lint && npm run contracts:check && npx tsc -b && npm run build` | exit `0` | 0 warnings, 41 API types, 298 modules |
| Vitest (VF-GM-03 + 기존 DOM + ACC-09 + ProblemCode) | `npx vitest run tests/vf-gm-03-file-explorer-ux.test.tsx tests/inv-file-explorer-dom.test.tsx tests/fabric-observation.test.tsx tests/acc09-contrast-tokens.test.tsx tests/fixture-problem-codes-integrity.test.ts` | exit `0` | 5 files / 93 passed (`vf-gm-03` 6/6, `border-subtle` `458/31`) |
| Python 라우트·무결성·계약 게이트 | `pytest -p no:typeguard tests/test_route_coverage.py` + `check_frontend_integrity.py` + `check_contract_bindings.py` | exit `0` | 41 passed, 0 violations, 57 fixtures |
| 단독 제품 진입점 실브라우저 (`a6a06506`, `cleanCheckout=true`) | `python tools/verify_vf_gm_03_file_explorer_browser.py --run-context standalone-vf-gm-03-r1-on-bdac371d --output docs/vault/30_Development/Evidence/vf-gm-03/vf-gm-03-file-explorer-evidence.json` | exit `0` | 10 Draft 2020-12 스키마 검증(실시간 POST 5건), `v1.0.0→v2.0.0` 파일 피커·503 동일 Idempotency-Key 재시도·키 회전, `409 GRAPH-0002`·`403 AUTH-0030`, 부분 실패 2종(`resolve+replica 503` 재조회 복구, `POST 201+refresh 503` 보존), `1280/1440/390` 내부 넘침 `0px`, Dark `5.78:1` / Light `5.02:1` |
| 4-PR 격리 결합 실브라우저 (`9527447a` = `a6a06506` + PR #419 `387a3599` + PR #420 `b289c365` + PR #421 `3eaa0580`, 충돌 0건, `cleanCheckout=true`) | `python tools/verify_vf_gm_03_file_explorer_browser.py --require-mobile-desktop-window-fit --run-context isolated-combined-vfgm03-r1-plus-pr419-pr420-pr421 --output docs/vault/30_Development/Evidence/vf-gm-03/vf-gm-03-combined-pr419-pr420-pr421-390px-evidence.json` | exit `0` | 충돌 0건, `390x844` `docScrollWidth=390`, `windowRect=16..374 (width=358)`, `rootOverflowPx=0`, Dark `5.78:1` / Light `5.02:1` |

- **검증기 SHA-256 (`tools/verify_vf_gm_03_file_explorer_browser.py`)**: `0ae413edb2665196747f537f99588be35825cdf37bab47d6247e43611e4f858c`.
- **검증 경계**: `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`.
- **다음 담당자**: `Codex` 독립 검토. 실제 인증된 PostgreSQL/스토리지 백엔드 E2E, 통합 병합 및 운영 인수는 각 소유자에게 남아 있다.

## 4. Codex 독립 리뷰(`c935660e`) 4건 후속 조치 (Commit A3: `a4fbc53d1ccb574c3ad85ab7078444b10635b897`)

1. **확정 201 이후 목록 새로고침 실패 시 읽기 전용 재시도 및 경고 해제 (`InvCatalogueUploadPanel.tsx`, `InvFileExplorer.tsx`)**:
   - `201 Created` 확정 페이로드 지문(`committedSubmission`)을 유지해, 변경 없는 폼에서 `Enter` 재제출 시 2차 `POST`(및 허위 `409 GRAPH-0002`)를 절대 발행하지 않고 실패한 `GET` 새로고침만 재실행하도록 수정했다.
   - 부분 실패 경고 배너에 명시적 읽기 전용 복구 버튼(`data-testid="inv-upload-refresh-retry-btn"`, `목록 다시 불러오기`)을 제공하고, 해당 버튼·동일 폼 `Enter`·상단 `목록 새로고침`(`catalogueSyncedSeq` 동기화) 중 어느 경로로든 `GET`이 성공하면 부분 실패 경고를 즉시 제거하며, 이후에도 동일 폼 재제출은 추가 `POST`를 차단한다. 반면 버전/경로 변경 시에는 새 `Idempotency-Key`로 의도된 신규 `POST`를 정상 전송하고, 커밋 전 `503` 재시도의 동일 `Idempotency-Key` 재사용도 그대로 보존했다.
2. **VF-CL-01 정본 `name@version` URI 파싱 (`fabricObservation.ts`)**:
   - `extractInvUriVersion`을 `src/saintvision/storage/pathsafe.py`의 `build_uri`/`parse_uri` 문법(`inv://datasets/<name>@<version>/<relativePath>`, `inv://models/<name>@<version>/<relativePath>`)에 정확히 일치시켜 중첩 경로(`splits/train.parquet`, `pacs-cxr/shards/weights.safetensors`)에서 `v1.0.0`/`v2.0.0` 배지가 정확히 표출되도록 수정하고 `buildProjectDataLocationPayload`에서 `name` 내 `@`/`/`를 거부하도록 보강했다.
3. **로컬 파일 피커 원본 바이너리 SHA-256 미리보기 (`InvCatalogueUploadPanel.tsx`)**:
   - `file.text()` 기반 UTF-8 재인코딩 해시를 제거하고 `file.arrayBuffer()` → `Uint8Array` 원본 바이트를 `calculateSha256`에 전달하도록 수정해, 비-UTF-8 바이너리(`FF 00 80 41`, 4 bytes)에서 정확한 원본 SHA-256 `b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638`을 산출함을 확인했다.
4. **Commit A3 (`a4fbc53d`) 실측 검증 요약 (`toolSha256`: `f70fc0337de7d8de296fd478ee8d6060d972f3d9d3930a7679502f722fee520f`)**:
   - **웹 정적·단위 게이트**: `npm run lint` + `npm run contracts:check` + `npx tsc -b` + `npm run build` + Vitest 6파일 `111/111` 통과(`vf-gm-03-file-explorer-ux.test.tsx` 8/8, `acc09-contrast-tokens.test.tsx` 46/46 `458/31`, `fixture-problem-codes-integrity.test.ts` 1/1).
   - **Python 게이트**: `pytest -p no:typeguard tests/test_route_coverage.py` (`41 passed`), `check_frontend_integrity.py` (`0 violations`).
   - **단독 제품 진입점 실브라우저 (`a4fbc53d`, `cleanCheckout=true`)**: 실제 백엔드 `pathsafe.build_uri` 기반 중첩 `datasets`/`models` URI 배지(`v1.0.0`, `v2.0.0`, `v2.1.0`, `v2.3.0`), `FF 00 80 41` 원본 바이너리 SHA-256 일치, `2.0.0` 사전 503 동일 키 재시도(`POST=2, persisted=1`), `2.1.0` 201+503 후 동일 폼 `Enter` 읽기 전용 복구(`POST=1, persisted=1`, 경고 해제, 409 0건), `2.2.0` 상단 `목록 새로고침` 경고 해제 + `Enter` 비재전송(`POST=1, persisted=1`) + 신규 `2.3.0` 등록(`POST=1, persisted=1`), Dark `5.78:1` / Light `5.02:1` 통과 (`docs/vault/30_Development/Evidence/vf-gm-03/vf-gm-03-file-explorer-evidence.json`).
   - **4-PR 격리 결합 실브라우저 (`67f32039` = `a4fbc53d` + PR #419 `387a3599` + PR #420 `b289c365` + PR #421 `3eaa0580`, 충돌 0건, `cleanCheckout=true`)**: 동일 전수 항목 + `--require-mobile-desktop-window-fit`(`390x844` `docScrollWidth=390`, `windowRect=16..374`, `rootOverflowPx=0`) 통과 (`docs/vault/30_Development/Evidence/vf-gm-03/vf-gm-03-combined-pr419-pr420-pr421-390px-evidence.json`).
   - **다음 담당자**: `Codex` 독립 재검증 (`a4fbc53d` 및 증빙 커밋 기준). 실인증 스토리지 E2E·병합·운영 인수는 각 소유자 유지 (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`).
