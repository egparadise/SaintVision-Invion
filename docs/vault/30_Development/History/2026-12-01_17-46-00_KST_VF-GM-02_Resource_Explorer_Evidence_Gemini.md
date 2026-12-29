---
doc_id: "HIST-VF-GM-02-20261201-001"
title: "VF-GM-02 My Computer / Resource Explorer 논리 총합 vs 물리 토폴로지 검증 보고"
version: "1.1.0"
status: "proposed"
author: "Gemini"
updated: "2026-12-01T18:38:00+09:00"
source_of_truth: "Git"
---

# VF-GM-02 My Computer / Resource Explorer 논리 총합 vs 물리 토폴로지 검증 보고

## 1. 작업 범위 및 Codex 리뷰 (`85055928`) 조치 요약

- **대상 카드**: `VF-GM-02` (My Computer / Resource Explorer — 논리 총합 + 물리 토폴로지 검증)
- **소유 / 독립 검토**: Owner `Gemini` / Reviewer `Codex`
- **작업 브랜치 / 베이스 SHA**: `agent/gemini/vf-gm-02-resource-explorer-evidence` (base `bdac371d22a32fa208052e2ce7f17a02dee5577f` = `origin/integration/all-agents-unified`)
- **PR #419 (`VF-GM-01`) 보존**: PR #419 reviewed head `387a359995e86176ffaf7e4fdc2b90914906b414`는 수정·머지하지 않고 원형 보존했다. `App.tsx`와 `DesktopShell.tsx`의 이번 수정은 PR #419와 겹치지 않는 영역에 배치되어 격리 워크트리 병합 시 충돌 0건(`Auto-merging`)을 확인했다.

### Codex 독립 리뷰 (`85055928`) 4건 전수 조치 (Commit A2: `709ad3d51035700479985c298211952579544043`)

1. **정본 리소스 계약 결속 및 미관측 텔레메트리 vs 실측 0 구분 (`ResourceExplorer.tsx`, `verify_vf_gm_02_resource_explorer_browser.py`)**:
   - 정본 `NodePageResponse` (`contracts/node-page-response.schema.json`)는 설계상 텔레메트리를 생략하며 `active` 상태를 사용한다. 기존에는 텔레메트리가 부재할 때 `logical-gpu-card`가 `없음 (0장)` / `0 B`를, `logical-vcpu-card`가 `스케줄 가용: 0 Cores`를, 노드 카드가 `(0 가용)`을 출력하던 결함을 수정했다.
   - 이제 텔레메트리 부재 시 `용량 미확인`, `스케줄 가용: 미확인`, `장치 미확인`, `총 VRAM: 미확인`, `CPU: 용량 미확인 (가용 미확인)`으로 명시하고, 실측 0대 GPU일 때만 `없음 (0장)` / `0 B`를 출력하며, GPU 대수는 있으나 VRAM이 `NaN`/부재일 때도 `총 VRAM: 미확인`을 유지한다. 정본 `active` 노드를 온라인/활성 카운트에 반영했다.
   - 문서화된 정본 용량·사용량 출처인 `PoolCapacityResponse` (`nodes[]` 실측/미측정 분해표 + `unmeasuredNodes` 배너)와 `NodeResourceUsageResponse` (`GET /v1/projects/{project}/nodes/{nodeId}/resource-usage`, `execution-kernel`, `measured: true/false` 구분)를 `ResourceExplorer`의 자원 풀 탭과 노드 상세 탭에 결속했다 (`border-subtle` 458/31 ACC-09 래칫 0건 변동).
   - 브라우저 검증기의 모든 정본 픽스처를 `jsonschema.Draft202012Validator`로 11개 스키마에 대해 사전 검증하도록 교체했으며, 기존 5노드 확장 호환 시나리오는 `legacyEnrichedCompatibilityScenario` (`canonicalSchemaFixture: false`)로 명확히 분리했다.
2. **문서화된 인벤토리 페이지네이션 추적 (`App.tsx`)**:
   - `fetchNodes()`가 `/v1/projects/{project}/nodes` 미지원(404) 시 `/v1/nodes`로 폴백한 뒤 `nextCursor` (`?cursor=...`)를 순환 방지(`seenCursors`) 및 상한 가드(`MAX_NODE_PAGES=100`)와 함께 끝까지 수집하도록 수정했다.
   - 2페이지의 `lost` 노드가 인벤토리 표시와 스케줄 가용치 합계(0 클램프) 양쪽에 정확히 반영되며, 페이지네이션 도중 2페이지 HTTP 500 발생 시 부분 1페이지 합계를 노출하지 않고 fail-closed 에러 및 재시도로 전환됨을 검증했다.
3. **Web Desktop `My Computer` 장애·재시도 상태 전달 (`App.tsx`, `DesktopShell.tsx`)**:
   - `App.tsx` → `DesktopShell.tsx` → `ResourceExplorer` (`my-computer` 창)로 `nodesState`, `nodesError`, `lastNodesFetchedAt`, `onRetryNodes={onRefreshNodes}`를 전달했다.
   - 초기 HTTP 500 상태에서 Web Desktop 진입 시 거짓 빈 레지스트리 문구 대신 `nodes-fetch-error-banner` (`role="alert"`) + `nodes-retry-btn`이 표시되며, 창 내부 재시도로 복구되고, 기존 성공 후 후속 조회 실패 시에도 잔존 카드를 비우고 창 내부 재시도로 복구됨을 실브라우저로 검증했다 (Classic Portal 복구 검증 유지).
4. **모바일 `390x844` 증거 범위 명시 및 PR #419 (`387a3599`) 격리 결합 검증**:
   - 단독 PR #420 (`bdac371d` 베이스) 증거에서는 포털 `ResourceExplorer` 컨테이너 적합성(`342/342`, 5개 전 탭, `90/90` 9-point 히트)과 공유 `Header.tsx` 문서 폭(`1316px`) 및 PR #419 미병합 `My Computer` 창 좌표(`x=40..398`, `windowFitsViewport: false`)를 분리·정직하게 기록했다.
   - 별도 임시 격리 워크트리에서 Commit A2 (`709ad3d5`) + PR #419 (`387a3599`)를 무충돌 병합(`faa783ff`)한 뒤 `--require-mobile-desktop-window-fit`으로 실행해 `390x844` `My Computer` 창 좌표 `x=16..374` (`width=358`, `windowFitsViewport: true`), `desktopDocScrollWidth=390`, `desktopScrollLeft=0`, 창 내부 `ResourceExplorer` `356/356` (5개 전 탭 0px 넘침), `36/36` 히트 테스트를 실측했다.

## 2. 실측 검증 결과 (Commit A2: `709ad3d51035700479985c298211952579544043`)

| 검증 항목 | 명령 | 결과 | 비고 |
| --- | --- | --- | --- |
| ESLint | `cd apps/web && npm run lint` | exit `0` | 0 errors, 0 warnings |
| API 응답 계약 검증 | `cd apps/web && npm run contracts:check` | exit `0` | 41 API response TS types PASS |
| TypeScript & Vite 빌드 | `cd apps/web && npx tsc -b && npm run build` | exit `0` | 297 modules built |
| Vitest 회귀 (9파일) | `npx vitest run tests/vf-gm-02-resource-explorer-topology.test.tsx ...` | exit `0` | 9 files / 162 passed (ACC-09 `458/31` 포함) |
| 라우트 커버리지 & 불변식 | `python -m pytest -p no:typeguard tests/test_route_coverage.py` | exit `0` | 41 passed |
| 프런트엔드 무결성 | `PYTHONUTF8=1 python tools/check_frontend_integrity.py` | exit `0` | 94 files, 9 rules, 0 violations |
| 계약 바인딩 | `python tools/check_contract_bindings.py` | exit `0` | 57 fixtures, 21 bound types, 14 replay guards |
| 단독 실브라우저 Chromium 검증 (clean checkout) | `python tools/verify_vf_gm_02_resource_explorer_browser.py --run-context standalone-pr420-against-bdac371d --output docs/vault/30_Development/Evidence/vf-gm-02/vf-gm-02-resource-explorer-evidence.json` | exit `0` | `sourceRevision=709ad3d51035700479985c298211952579544043`, `cleanCheckout=true`, `toolSha256=240006eb8ec43502539d44285406318f4d1ad6db8673328ca2bb01be659e3817` |
| 격리 결합 실브라우저 검증 (PR #420 + PR #419 `387a3599`) | `python tools/verify_vf_gm_02_resource_explorer_browser.py --require-mobile-desktop-window-fit --run-context isolated-combined-pr420-709ad3d5-plus-pr419-387a3599 --output docs/vault/30_Development/Evidence/vf-gm-02/vf-gm-02-combined-pr419-390px-evidence.json` | exit `0` | `sourceRevision=faa783ff8cb5fc97962e3716e0009e6e3d23e676`, `390x844` 창 `x=16..374`, `356/356` 5탭 0px 넘침, `36/36` 히트 |

## 3. 검증 경계 및 잔여 인수 항목

- **합성 정본 계약 범위 명시**: 두 브라우저 증거 파일(`vf-gm-02-resource-explorer-evidence.json`, `vf-gm-02-combined-pr419-390px-evidence.json`) 모두 `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`이며, 실제 5노드 물리 장비 텔레메트리·실제 IdP 로그인·운영자 인수(`U1-U6`) 합격으로 승격하지 않는다.
- **다음 담당자 및 첫 행동**: `Codex` — PR #420 원격 CI 전수 녹색 확인 후 Commit A2 (`709ad3d51035700479985c298211952579544043`)와 갱신된 단독/결합 증거 2건을 독립 재검토한다. 병합과 실환경 인수는 각 담당 소유자에게 유지한다.
