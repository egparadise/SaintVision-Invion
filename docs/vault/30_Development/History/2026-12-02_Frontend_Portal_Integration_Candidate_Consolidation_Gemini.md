---
doc_id: "GEMINI-FRONTEND-PORTAL-INTEGRATION-CANDIDATE-20261202"
title: "프론트엔드·포털 통합 후보 통합 매핑 보고 (bdac371d → 2322d02c + PR #428 증거)"
version: "1.0.0"
status: "review"
author: "Gemini"
reviewer: "Codex, Claude"
updated: "2026-12-02T14:52:00+09:00"
source_of_truth: "Git"
tags: ["integration-candidate", "frontend", "portal", "vf-gm", "pr-418", "pr-428", "consolidation", "gemini"]
---

# 프론트엔드·포털 통합 후보 통합 매핑 보고

> [!IMPORTANT]
> - 본 브랜치 `agent/gemini/frontend-portal-integration-candidate`는 기존에 검증된 통합 리허설 후보 `origin/agent/claude/sec-vf-001-desktop-browser-repin`(`2322d02cc7031b69de49358d19d9f5281e47b999`, 기준 `integration/all-agents-unified` `bdac371d22a32fa208052e2ce7f17a02dee5577f`)를 그대로 재사용하고, 실제 누락된 검토 완료 프론트엔드 증거(`cd9602e8` + PR #428 `03779752`의 6개 증거/프로브 파일)와 본 매핑 문서만 추가한 격리 후보이다.
> - 제품 코드(`apps/web/`, `deploy/`), 워크플로(`.github/workflows/`), VF-GM-06 검증기(`tools/verify_vf_gm_06_browser_matrix_https.py`), AC-11 보안 allowlist/registry 핀은 `2322d02c` 대비 **단 1바이트도 변경하지 않았다**.
> - 백엔드 무관 작업(`PR #425` S02-DB, `src/`, `services/`, `migrations/`)은 포함하지 않았으며, 공유 브랜치 병합·배포·포털 실연동·운영 인수는 수행하지 않았다.

## 1. 기존 후보 재사용 및 정확한 테스트 트리 보존

`2322d02c`와 각 개별 PR 헤드를 파일 단위로 전수 대조한 결과, 검토 완료된 프론트엔드·포털 제품 코드 변경분은 모두 `2322d02c`에 이미 반영되어 있었으며 유일한 누락은 `cd9602e8` + PR #428(`03779752`)의 헤더 390px 증거·장문 이름 브라우저 프로브 6개 파일뿐이었다.

| 고정 트리 / 아티팩트 | SHA / SHA-256 | 보존 구간 |
|---|---|---|
| `apps/web` tree | `c4fe28fa9f6a43688b6a8917240bae7c10aa5e87` | `16708b74` = `2d114fc8` = `aa34316a` = `08c8835e` = `2322d02c` = 본 후보 HEAD |
| `deploy` tree | `e8bf7516e0a8` | `16708b74` = `2d114fc8` = `aa34316a` = `08c8835e` = `2322d02c` = 본 후보 HEAD |
| `.github/workflows/desktop-browser.yml` blob | `3c457430` | `927083d0` = `aa34316a` = `08c8835e` = `2322d02c` = 본 후보 HEAD |
| `tools/verify_vf_gm_06_browser_matrix_https.py` SHA-256 | `7c6db8078a6d7c73420fe340586117f333d2bbfacad47463577cec8e1948a60b` | `1731cf36` = `aa34316a` = `08c8835e` = `2322d02c` = 본 후보 HEAD |
| `src/`, `services/`, `migrations/` 변경 파일 수 | `0` | 프론트엔드·포털 스택 한정 |

## 2. PR 헤드 → 통합 후보 커밋 매핑

| 원본 PR / 브랜치 | 원본 Head SHA | 후보 내 반영 커밋 | 범위·정합 상태 | 독립 검토 / 근거 |
|---|---|---|---|---|
| PR #418 (`agent/gemini/unified-frontend-contract-abb7074e`) | `ac9f086dcd4423cab1c4c20d41245f9c8b649913` | `be0ba265` | 46/46 포함 (7개 공유 파일은 후속 PR/충돌 해소로 통합) | Codex 리허설 + Claude `d0310588` |
| PR #419 (`agent/gemini/vf-gm-01-desktop-shell-registry`) | `387a359995e86176ffaf7e4fdc2b90914906b414` | `99dc7249` | 15/15 포함 (3개 공유 파일은 후속 VF-GM 카드와 통합) | 검토 완료 + `check_vf_gm_registry.py` |
| PR #420 (`agent/gemini/vf-gm-02-resource-explorer-evidence`) | `b289c365c2e230d7fc88be56ad0b7a45abb40561` | `cc4bd226` | 8/8 포함 (3개 공유 파일은 후속 카드와 통합) | 검토 완료 |
| PR #421 (`agent/gemini/portal-header-390px-overflow-fix`) | `3eaa058013344cd60e3345c9110c07f49e374280` | `bcdb0cbd` + `27afcc79` | 8/8 포함 (`Header.tsx`·시험·검증기는 `cd9602e8` 정합) | Claude `d0310588` + `03779752` |
| PR #422 (`agent/gemini/vf-gm-03-file-explorer-inv-ux`) | `30569cab1dde6aeaab4eec7e8679de580a8d85d9` | `c3113c78` | **8/8 바이트 동일** | 검토 완료 |
| PR #423 (`agent/gemini/vf-gm-04-model-studio-shard-replica`) | `e60d3d7e8cf47966882f35fd43554242b2e9286e` | `0159c73e` | **8/8 바이트 동일** | 검토 완료 |
| PR #424 (`agent/gemini/vf-gm-05-terminal-ide-session-ux`) | `4286807aeac730655ee204cb91ef1f946f40d233` | `6213a1bd` | 17/17 포함 (5개 공유 파일은 후속 CSP/리허설과 통합) | 검토 완료 |
| PR #426 (`agent/codex/gateway-health-sw-freshness`) | `4f794e95dff0281b2c715ab8ea3af9df99314a2d` | `111305fb` | `/gateway-healthz` SW 우회 포함 (`sw.js`에 PR #427과 결합) | Codex 작성·검증 |
| PR #427 (`agent/gemini/csp-precompiled-ajv-sw-fix`) | `8804c8aaf745f20592dcd90a732843b7527e26a1` | `bdf662c5` | 13/13 포함 (사전컴파일 Ajv·`sw.js` no-store 설치·PR #418 validator 보존) | Codex 검토 + 8/8 CI 통과 |
| Header 조정 (`agent/gemini/reconcile-header-pr418-pr421`) + PR #428 (`agent/claude/header-cd9602e8-evidence`) | `cd9602e81098d9fa6c41a90341c1504475d9f45b` / `03779752840a5c25a42b1bc6e942721aa9e73e9c` | `27afcc79` + 본 후보 PR #428 증거 커밋 | 코드/테스트/390px 검증기는 `cd9602e8` 바이트 동일 + 누락 6개 증거/프로브 파일(`tools/verify_portal_header_long_name_browser.py` 포함) 바이트 동일 반영 | Claude `cd9602e8` ACCEPT + PR #428 `03779752` |
| Desktop gateway fixture 복구 | `16708b74b00fce8fae168112ba8302de68757088` | `16708b74` | `apps/web` `c4fe28fa9f6a` 확정 | Codex 결합 리허설 |
| VF-GM-06 Firefox BiDi·영구 WebKit 드라이버·Ubuntu CI·회귀 테스트 | `2d114fc8` → `08c8835e245fa329b3fb96eb0b6b5e51e7073908` | `2d114fc8`..`08c8835e` | Firefox sandbox, 5/54 산술 정정, WebKit 드라이버·TLS 음성 대조·스코프 로더·exit-1 회귀 전부 포함 | Claude `5e535782`·`da59ba0c`·`e61257a8`·`981765b8` RESOLVED |
| SEC-VF-001 desktop-browser workflow 핀 재고정 | `2322d02cc7031b69de49358d19d9f5281e47b999` | `ba28a5c7` → `450ed281` → `2322d02c` | allowlist blob `6169da8f`, registry blob `966a59b8`, Backend 2건 실패 해소 | Claude 작성 + Hosted Backend `46811689002` GREEN (Codex 검토 대기) |

## 3. 충돌 해소 내역

1. **`apps/web/src/shared/ui/Header.tsx` (PR #418 vs PR #421)**: `27afcc79`(`cd9602e8`)에서 Claude 검토 `d0310588` 기준으로 해소했다. 포맷된 표시 이름만 뱃지 텍스트와 `title`에 사용하고 180px 말줄임을 유지하며 원문 64-hex subject를 텍스트·속성·DOM에서 완전히 배제했다(`apps/web/tests/portal-header-responsive-a11y.test.tsx`, `apps/web/tests/portal-refresh-fleet-ui.test.tsx`, `tools/verify_portal_header_long_name_browser.py`로 검증).
2. **`apps/web/public/sw.js` (PR #426 vs PR #427)**: `bdf662c5`에서 PR #426의 `/gateway-healthz` 캐시 우회와 PR #427의 install 시 `no-store` 차단·정적 자산 프리캐시 정책을 모두 보존했다.
3. **`apps/web/src/shared/api/nodeCertificateObservation.ts` 및 `apps/web/tests/csp-static-validators-and-sw.test.ts` (PR #418 vs PR #427)**: `bdf662c5`에서 PR #418의 정본 `node-certificate-validator.mjs`와 PR #427의 사전컴파일 터미널 validator(`core-schema-validators.generated.js`)를 공존시켰다.
4. **`apps/web/src/app/App.tsx`, `DesktopShell.tsx`, `ResourceExplorer.tsx`, `types.ts`, `package.json` (PR #418–#424, #427)**: `be0ba265`..`16708b74` 순차 리허설로 해소되어 단일 `apps/web` 트리 `c4fe28fa9f6a43688b6a8917240bae7c10aa5e87`로 확정되었다.
5. **`.github/workflows/desktop-browser.yml` SEC-VF-001 핀 (`927083d0` vs 기존 `bb5708a8`)**: `ba28a5c7`..`2322d02c`에서 워크플로 blob `3c457430`에 맞춰 allowlist·security target·AC-11 importer 핀을 일괄 재고정했다.

## 4. 기존 Hosted CI 검증 매핑 (동일 코드·트리 재사용)

- **`2d114fc8`** (동일 `apps/web` `c4fe28fa9f6a`·`deploy` `e8bf7516e0a8`): 8/8 워크플로 GREEN — `Backend Build` (`46783907995`), `Core Build` (`46783913377`, `46791825595`), `Frontend Build & Test` (`46783918188`), `Desktop HTTP Browser Acceptance` (`46783923148`), `Documentation Build` (`46783927793`), `AC-11 Accessibility E2E Evidence` (`46783933018`), `.github/workflows/ac11-security-scan.yml` (`46783937606`), `Portal Login Journey Harness` (`46783028647`).
- **`aa34316a`** (동일 `apps/web` `c4fe28fa9f6a`·verifier `7c6db807...`·`desktop-browser.yml` `3c457430`): `Desktop HTTP Browser Acceptance` (`46800822900`, Chromium+WebKit) GREEN, `Portal Login Journey Harness` (`46800611391`) GREEN.
- **`2322d02c`** (동일 코드·테스트·워크플로·SEC-VF-001 핀): `Backend Build` (`46811689002`) GREEN (`08c8835e` run `46807142816`의 allowlist 2건 실패 해소).

## 5. 의도적으로 제외한 항목

- **PR #425 (`5611d407`, S02-DB audit/RLS)**: 무관한 백엔드 트랙이므로 제외했다.
- **PR #417 (`4498fea6`, 5-node portal runner)**: 별도 fleet-5 백엔드 베이스(`agent/codex/fleet5-dashboard-canonical-resource-health-r1-20261108`)이므로 제외했다.
- **`agent/gemini/ac11-runbook-audience-client-fix` (`fb8b0dd7`)**: 아직 독립 검토를 거치지 않은 AC-11 운영 런북 문서 수정이므로 검토 완료 프론트엔드 후보에서 분리 유지했다.
- **`agent/claude/vf-gm-06-webkit-2d114fc8` (`06a95b36`)**: 영구 WebKit 드라이버(`f14f728c`..`08c8835e`)로 대체된 임시 타당성 shim이므로 제외했다.

## 6. 착지 전 실제 잔여 차단 요인 (Real Blockers)

1. **Codex의 SEC-VF-001 핀 재고정 검토 (`ba28a5c7..2322d02c`)**: Claude가 작성하고 Hosted Backend `46811689002`를 통과한 SEC-VF-001 allowlist/registry 재고정에 대해 SEC-DEF-001 작성자인 Codex의 독립 검토 승인이 필요하다.
2. **최종 후보 헤드의 exact-head Hosted CI 확인**: 제품·검증기·워크플로 코드는 `2d114fc8`/`aa34316a`/`2322d02c`에서 모두 통과했으나, 최종 후보 HEAD 자체에 대한 hosted workflow 실행은 Codex가 관할한다.
3. **시한성 VF-CL-04 CI attestation 만료 (`2026-12-04T07:29:03Z` / 16:29 KST, Claude `3d7e9b44`)**: `bdac371d` 기준 VF-CL-04 attestation 아티팩트(`run 41792498330` at `fd1530d9`)가 2026-12-04 07:29:03Z에 만료되면 모든 브랜치의 hosted Core `test_the_shipped_registry_agrees_with_this_tree`가 실패한다. Codex가 `integration/all-agents-unified`에서 `.github/workflows/s12-acceptance-evidence.yml`을 재실행하고 Claude가 4개 파일을 재결속해야 한다.
4. **외부/운영자 인수(비코드 보류)**: 실사내망 IdP/CA, 독립 승인 로컬 MFA operator client, 사용자 기기 AC-11 접근성 수동 인수, macOS/iOS Safari 앱, 포털 실연동·운영 배포는 별도 보류 상태를 유지한다.
