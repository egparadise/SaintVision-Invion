---
doc_id: "AC11-FIELD-INPUT"
version: "1.0.0"
title: "후보 변경 없는 AC-11 현장 입력"
status: "review"
author: "Codex"
updated: "2027-01-01"
source_of_truth: "docs/vault"
---

# 후보 변경 없는 AC-11 현장 입력

2027-01-01 05:20 KST · AC11-FIELD-INPUT · Codex 담당, Codex 1 독립 검토, Codex 3 인계 예정. egparadise/ac11-field-evidence-input 기준 d772d07c6459b2c1a87ecd3b5c9e5246122fa667.
INDEX-PROGRESS-001 1.0.389, WORKBOARD-CODEX-001 1.0.350, GUIDE-001 1.1.0, ADR-INDEX-001 1.37.0, GOV-AGENT-001 1.1.3, GOV-GIT-001 1.1.4, agent-delivery 1.1.0, core-reliability 1.0.0.

- 05:33 KST Windows Python 3.14에서 python -m pytest -q로 test_ac11_field_input, test_collect_release_verdict, test_import_ac11_accessibility_evidence, test_aggregate_ac11_evidence, test_import_ac11_composite_long_soak, test_run_ac11_exact_sha_aggregate 모듈 431개 통과(exit 0). 처음에는 SQLAlchemy 부재(exit 4), 합성 복원 시각 오류, 축소한 보안 표본 연결 누락과 잘못된 ZIP 번호 조회 순서(exit 1)를 확인하고 수정했다.
- docs/ac11-field-input.md에 후보 전제와 현장 절차를 분리했다. 지정서와 원본은 공개하지 않는다. 합성 성공은 승인된 현장 인수가 아니다. 서명자, 사람 인증, 미승인 장애 기준, 관측창 합격을 시험 대역으로 구분했다. 실제 키 생성·현장 접속 없음. CI와 독립 승인 대기.
- 다음은 Codex 1의 검토 뒤 Codex 3이 최소 변경만 통합하는 일이다. 실제 후보 확정 전에 장애 기준 등록과 관측창 결정이 필요하다.

## 사용자 결정용 장애 복구 제안

다섯 대 중 관리 서버와 분리된 네 대에서 전원·통신·디스크 장애를 종류별로 각 장비 5회씩 총 60회 시험해 매번 60초 안에 이탈을 감지하고 오래된 권한으로 쓴 건수가 0이며 각 종류별 20회 중 19회 이상 복원되면 시연 합격으로 정할까요?

- 기존 근거는 Sprints/S07 분산 복구.md 37행의 AC-07 감지 60초·오래된 권한 쓰기 0·복구 목표 95%, S11_AC11_accessibility_e2e_hosted_target_v0.md 30행의 장애 세 종류, S11_AC11_composite_long_soak_target_v0.md 45~49행의 5대 구성이다. 이 값이 별도 장애 복구 축에 자동 적용되지는 않는다.
- 추천하는 종류별 20회는 S07 5노드 실 Node adapter 사양.md 89·133~135행의 제안에 근거한다. 총 60회와 종류별 합격선은 미승인이다. 12회는 종류별로 각 장비 한 번씩 확인해 복구율 입증에 쓰지 않는다. 시험하지 않으면 계속 미측정이다. 복구 완료의 독립 정의와 제한 시간은 미등록이며 임의의 시간 합격선을 추가하지 않았다.

## 05:42 KST 최소 변경 인계

- 제품 변경 5a4be908c6348b2484492f90a063f3629f974236을 Codex 1이 독립 검토했다. 검증기가 후보의 inv.scheduler.place로 재계산하며 snapshotId는 제출된 두 입력을 대조한다. DB에서 재생성하지 않는다. Codex 3에게 이 한 건만 전달했다.
- Windows Python 3.14 동일 6개 모듈 최종 435개(exit 0). tests/core/test_serving_anchors.py와 tests/test_route_coverage.py는 jsonschema 형식 확장 누락(exit 1) 보완 뒤 53개(exit 0). check_docs.py, check_ontology.py, sync_obsidian.py --check, check_contract_bindings.py, check_frontend_integrity.py, check_doc_single_source.py --ratchet 모두 exit 0. 공유 대상의 최신 진행판을 확인할 수 없어 전체 2303건 내보내기는 하지 않았다.
- GitHub Actions 53034853114는 시험 브랜치 99301f3a에서 최소 변경 5a4be908을 직접 체크아웃했다. Ubuntu Python 3.14에서 435개가 첫 실행에 통과했다. 임시 workflow는 7e5f9a66에서 제거했다.
- 174ee3c8은 별도의 관측창 분리 초안이다. 두 관련 모듈 76개(exit 0). 합본에서 제외하며 사용자 승인 전에는 활성화하지 않는다. AC11-TARGET-V1-DRAFT 기준은 변경하지 않았다. 운영 인수, 실제 다섯 장비와 이미지, 장비별 서명 원본, 사람 확인, 운영 승인자 명부 설치는 미확인이다.
