---
doc_id: "WORKBOARD-ORCA-001"
title: "Orca 작업 현황"
version: "1.0.8"
status: "review"
author: "Codex"
updated: "2026-12-15T17:19:56+09:00"
source_of_truth: "Git"
---

# Orca 작업 현황

## 2026-12-15 VF-CL attestation 현행화

- task `task_b29a5622386a`·후속 `task_aed105955117`, base `c94a968c`, evidence candidate `07288420801c1f070ec1af8cdf32731b38d62c1f`, worker Kimi.
- 한 일: 세 실패 로그를 대조하고 정식 S12 workflow_dispatch·OIDC attestation으로 만료 Evidence를 갱신했다. 기존 Backend·Core run을 중복 시작 없이 완료까지 확인했다.
- 확인한 것: run `49489620860`의 signature·repository·workflow·ref·head·receipt bytes가 독립 `VERIFIED`다. Backend `49491239076`은 3.12·3.14 각8648 passed·0 failed/error, Core `49491244767`은 9006 passed·0 failed/error로 모두 completed/success다.
- 다음 행동: reviewer가 `07288420`과 두 run을 검토하고 공유 브랜치 병합 여부를 결정한다. 운영 인수·공유 브랜치 직접 변경은 하지 않았다.
- 상세 정본: [[2026-12-15_16-49-03_KST_VFCL-RENEWAL_Kimi_검증보고]].

현재 관리 owner는 **Codex root(Orca 관리 역할 대행)**, 독립 reviewer는 Claude다. 별도 Orca 제품 구현 Agent가 동작했다고 주장하지 않는다. Run `run_e57ecd84a7bc`, 부모 카드 SUPERVISION-20261104.

| 관리 범위 | 현재 확인·다음 담당 |
|---|---|
| OR-01 진행·인계 | Index v1.0.391 기준. 각 Agent 결과의 실제 수신을 집계 중. 상세 증거는 아래 부모 History 한 곳에 둔다. |
| OR-02 소스·PR | 전체 OPEN234 source 감사와 legacy13 분류 완료. train79/PR405는 정상 착지. 원래 card owner를 바꾸지 않았다. |
| OR-03 CI | 현재 필수 hosted lane 실행은 가능하다. 과거 계정 제한은 역사로 보존하며 전역 결제/한도를 변경하지 않았다. |
| OR-04 운영 인수 | 원래48-task2 done/4 blocked/42 planned/0 ready. 입력 차단과 실제 인수를 source CI 성공과 구분한다. |

- Codex root: 착지 후 필수 CI와 AC11 집계를 감독. migration rehearsal의 client/server 호환 실패는 Claude 수정 카드로 배정했다.
- Codex 운영 worker `ctx_81cc0efa0eea`: 새 r5 private packet을 봉인했고 worker 종료·재개 뒤 서비스 유지와 실제 context 검증을 인계한다. 격리 runtime·IdP 준비를 마쳤으나 S4U 등록은 실제OS권한으로 거부됐다. 인증서 예약은 아직 없다.
- Claude: 새 서명 증거와 운영 packet의 독립 검토, AC11 client 호환 수정. 자기 수정은 root가 검토한다.
- Gemini: 초기 UI F1~F4 작성 결과를 수신했다. F5/timer의 실제 후속 작성자는 Codex이며, 실장비 브라우저·접근성 인수는 미완료다.

작업한 것·명령/exit·SHA/CI·다음 행동의 **단일 상세 정본**: [[2026-11-04_전체개발_통합검증과_감독_결과_Codex]]. r5 실행 수명은 [[2026-11-04_r5_서비스수명_오류와_복구_감독_Codex]]. 이전 원문은 [[2026-11-04_Orca_작업판_기존본문_보존_Codex]]에 보존했다. 공통 진행은 [[전체 개발 진행 현황]]을 따른다.
