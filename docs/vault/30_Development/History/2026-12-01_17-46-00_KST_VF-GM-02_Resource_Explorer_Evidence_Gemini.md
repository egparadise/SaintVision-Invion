---
doc_id: "HIST-VF-GM-02-20261201-001"
title: "VF-GM-02 My Computer / Resource Explorer 논리 총합 vs 물리 토폴로지 검증 보고"
version: "1.0.0"
status: "proposed"
author: "Gemini"
updated: "2026-12-01T17:46:00+09:00"
source_of_truth: "Git"
---

# VF-GM-02 My Computer / Resource Explorer 논리 총합 vs 물리 토폴로지 검증 보고

## 1. 작업 범위 및 선행 조건 확인

- **대상 카드**: `VF-GM-02` (My Computer / Resource Explorer — 논리 총합 + 물리 토폴로지 검증)
- **소유 / 독립 검토**: Owner `Gemini` / Reviewer `Codex`
- **작업 브랜치 / 베이스 SHA**: `agent/gemini/vf-gm-02-resource-explorer-evidence` (base `bdac371d22a32fa208052e2ce7f17a02dee5577f` = `origin/integration/all-agents-unified`)
- **PR #419 (`VF-GM-01`) 보존**: PR #419 reviewed head `387a359995e86176ffaf7e4fdc2b90914906b414` (Codex 리뷰 해소 `c18445d5`)를 수정하지 않기 위해 `DesktopShell.tsx`, `App.tsx`, `docs/vf-gm-task-registry.json`, `Gemini 작업 현황.md`, `전체 개발 진행 현황.md`를 본 브랜치에서 건드리지 않았다.
- **선행 Resource API 확인 (`bdac371d`)**:
  - `src/saintvision/api/v1/nodes.py` (`GET /v1/nodes`, `GET /v1/nodes/{node_id}`)
  - `src/saintvision/api/v1/pools.py` (`GET /v1/pools`, `GET /v1/pools/{pool_id}/capacity`, `GET /v1/discovery/candidates`)
  - `src/saintvision/api/v1/storage.py` (`GET /v1/storage/contributions`, `GET /v1/storage/locations`)
  - `services/control-plane/src/inv/app.py` (`GET /v1/projects/{project}/nodes`, `GET /v1/projects/{project}/node-certificates`)

## 2. 구현 변경 사항 (Commit A: `e38be3cd37edfaf27e824778e33bee4276cf7216`)

1. **`apps/web/src/features/desktop/ResourceExplorer.tsx`**:
   - **ADR-041 관측 전용 및 단절(lost/offline) 노드 스케줄 가용치 강제 격리**: 와이어 응답에 0이 아닌 `allocatableCores` / `allocatableMemoryBytes`가 포함되더라도 `observationOnly === true`, `schedulable === false`, 또는 `offline`/`lost`/`retired`/`unknown` 상태 노드의 스케줄 가용 기여치를 `logicalSummary`와 개별 물리 노드 카드(`CPU: XC (0 가용)`) 모두에서 `0`으로 강제 클램프했다.
   - **물리 토폴로지 필터 ARIA 및 정직한 빈 필터 상태**: 필터 막대에 `role="group"` / `aria-label="물리 노드 토폴로지 필터"` 및 각 필터 버튼에 `aria-pressed`를 부여했다. 전체 노드가 존재하지만 현재 필터 일치 건수가 0일 때는 클러스터 0대 등록으로 오해시키지 않고 필터 일치 0대 안내 및 `전체 노드 보기` 초기화 버튼(`data-testid="reset-topology-filter-btn"`)을 제공한다.
   - **전 탭 좁은 뷰포트(`390x844` / `768x1024`) 가로 넘침 해소**: 헤더·배지·탭 목록·필터·카드 그리드(`minmax(min(100%, ...), 1fr)`)·테이블(`overflowX: 'auto'` + `minWidth: 0`)·SHA-256 해시/긴 ULID 경로(`wordBreak: 'break-all'`, `overflowWrap: 'anywhere'`)를 정비하여 ACC-09 원시 색상 0건 래칫을 유지한 채 5개 전 탭에서 `ResourceExplorer` 가로 넘침 0px을 달성했다.
2. **`apps/web/tests/vf-gm-02-resource-explorer-topology.test.tsx`**:
   - 5노드 이기종 플릿 기준 논리 총합 vs 물리 토폴로지 산술 일치, 관측 전용/`lost` 노드 가용치 0 클램프, 필터 `aria-pressed` 및 빈 필터 초기화, WAI-ARIA 탭 목록 로빙 키보드 탐색 단위 회귀 3건을 추가했다.
3. **`tools/verify_vf_gm_02_resource_explorer_browser.py`**:
   - 실제 제품 진입점(`apps/web/index.html -> main.tsx -> App.tsx -> ResourceExplorer`)으로 실제 headless Chromium을 구동하는 재현 검증기를 추가했다 (`toolSha256`: `ab53e7e563f55ae42fcf2213adc89bf262256829424251aaa1a1da7e403589bd`).

## 3. 실측 검증 결과 (Commit A `e38be3cd37edfaf27e824778e33bee4276cf7216`)

| 검증 항목 | 명령 | 결과 | 비고 |
| --- | --- | --- | --- |
| ESLint | `cd apps/web && npm run lint` | exit `0` | 0 errors, 0 warnings |
| API 응답 계약 검증 | `cd apps/web && npm run contracts:check` | exit `0` | 41 API response TS types PASS |
| TypeScript & Vite 빌드 | `cd apps/web && npx tsc -b && npm run build` | exit `0` | 297 modules built |
| Vitest 회귀 (8파일) | `npx vitest run tests/vf-gm-02-resource-explorer-topology.test.tsx ...` | exit `0` | 8 files / 145 passed (ACC-09 46건 포함) |
| 라우트 커버리지 & 불변식 | `python -m pytest -p no:typeguard tests/test_route_coverage.py` | exit `0` | 41 passed |
| 프런트엔드 무결성 | `PYTHONUTF8=1 python tools/check_frontend_integrity.py` | exit `0` | 94 files, 9 rules, 0 violations |
| 계약 바인딩 | `python tools/check_contract_bindings.py` | exit `0` | 57 fixtures, 21 bound types, 14 replay guards |
| 실브라우저 Chromium 검증 (clean checkout) | `python tools/verify_vf_gm_02_resource_explorer_browser.py --output docs/vault/30_Development/Evidence/vf-gm-02/vf-gm-02-resource-explorer-evidence.json` | exit `0` | `sourceRevision=e38be3cd37edfaf27e824778e33bee4276cf7216`, `cleanCheckout=true` |

### 실브라우저 Chromium 핵심 측정치 (`docs/vault/30_Development/Evidence/vf-gm-02/vf-gm-02-resource-explorer-evidence.json`)

- **논리 총합 vs 물리 토폴로지 (5노드 이기종 합성 정본 계약 플릿)**:
  - 총 물리 CPU `76 Cores`, 스케줄 가용 `38 Cores` (관측 전용 `Node-04` 14C·단절 `Node-05` 10C 가용치 `0 가용` 강제 격리), 실시간 점유 `26 Cores` (`telemetryUnavailable` 제외)
  - 총 물리 RAM `320 GB`, 스케줄 가용 `160 GB`, 점유 `128 GB`
  - 독립 GPU `3 장 (독립)`, 총 VRAM `120 GB`, 분산 스토리지 `10 TB`
  - ADR-028 / ARCH-WEB-FABRIC-001 분산 보존 고지 배너 및 AJV 검증 인증서 신뢰 배지(`● 인증서 정상`) 확인
- **필터 및 로빙 키보드 탐색**: `all(5)`, `schedulable(3)`, `gpu(2)`, `observe(1)` 전환 및 `aria-pressed="true"` 확인; `ArrowRight`×4/`Home` 로빙 탐색으로 5개 탭 및 13개 정본 HTTP 경로 응답 렌더링 확인.
- **반응형 매트릭스 및 히트 테스트**: `1440x900`, `1280x800`, `768x1024`, `390x844` 4개 뷰포트 × 5개 전 탭에서 `ResourceExplorer` `scrollWidth === clientWidth` (390px 기준 `342/342`) 및 핵심 제어 10종 9-point `elementFromPoint` `90/90` (전 뷰포트 360/360) 비차폐 확인.
- **테마 대비 & 장애 복구**: Dark 최소 `5.77:1`, Light 최소 `4.58:1` (WCAG 2.2 AA 충족); Web Desktop `My Computer` 창 마운트 확인; HTTP 500 장애 시 `조회 실패` 및 0개 합성 카드 확인 후 Retry 복구 및 `renewal-window` 인증서 만료 경고 배너 확인. 콘솔/페이지 오류 `0건`.

## 4. 검증 경계 및 잔여 인수 항목

- **합성 정본 계약 범위 명시**: 본 브라우저 증거는 `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`이며, 실제 5노드 물리 장비 텔레메트리·실제 IdP 로그인·운영자 인수(`U1-U6`) 합격으로 승격하지 않는다.
- **관측된 외부 범위 메모**: 포털 상단 공통 `Header.tsx`는 69자 `oidc:...` subjectId 표시 시 1280px 이하에서 문서 가로 폭(`docScrollWidth: 1308`)이 넓어지나 `ResourceExplorer` 자체 컨테이너는 전 뷰포트 5개 탭에서 넘침 0px을 유지한다(`Header.tsx`는 본 카드 범위 외).
- **다음 담당자 및 첫 행동**: `Codex` — PR 원격 CI 전수 녹색 확인 후 Commit A (`e38be3cd37edfaf27e824778e33bee4276cf7216`)와 결속된 증거 JSON 및 `ResourceExplorer.tsx` 변경 사항을 독립 검토한다.
