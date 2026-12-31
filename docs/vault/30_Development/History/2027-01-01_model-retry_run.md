---
doc_id: "HISTORY-MODEL-RETRY-RUN-20270101"
title: "로컬 모델 수동 재시도 실행 기록"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2027-01-01T05:49:00+09:00"
source_of_truth: "Git"
---

# 로컬 모델 수동 재시도 실행 기록

## 범위와 근거

2027-01-01 05:34 KST 시작. MODEL-RUN-RETRY, Codex 작성, Codex 1 독립 검토 요청.
egparadise/model-run-retry, 기준 d772d07c. INDEX-PROGRESS-001 1.0.389,
WORKBOARD-CODEX-001 1.0.350, GUIDE-001 1.1.0, ADR-INDEX-001 1.37.0,
ROADMAP-VIRTUAL-COMPUTER-001 1.0.0, GOV-AGENT-001 1.1.3, GOV-GIT-001 1.1.4.
agent-delivery 및 core-reliability 1.1.0을 적용했다.

## 구현과 확인

e87c3543과 735f06a5에서 관측과 배치, 입력 고정, 두 사람 승인, 실행 큐와 재시도를 연결했다.
e43a8160은 선택 모델 루트 및 표본 설정과 이전 볼륨 선택을 추가했다.
DB와 노드 계약, 판정 기준은 유지했다. 합성 선형 계산의 부모만 결과 계산 뒤 코드 7로 종료한다.
재시도는 새 승인 두 건을 받고 결과 7을 출력한다. 외부 AI와 모델 평가는 범위 밖이다.

Windows에서 python tools/check_docs.py, check_ontology.py, sync_obsidian.py --check,
check_contract_bindings.py, check_frontend_integrity.py, check_doc_single_source.py --ratchet,
check_response_freshness.py는 각각 exit 0이었다. 동기화 점검은 충돌 0, 기록 추가 뒤 대기 2304건으로
오래된 공유본 일괄 덮어쓰기를 피하기 위해 적용하지 않았다.
Python 3.14에서 pytest -q로 serving_anchors, route_coverage, model_retry_http_contract,
server_config_volume, model_registry_config를 실행해 exit 0, 126 통과, 7 생략이었다.
심볼릭 링크 권한과 FIFO 및 컨테이너 이미지가 필요한 항목이다.
최초 GitHub 실행 53035457859는 exit 1이고 21 통과, 2 실패였다.
[[2027-01-01_model-retry_errors]]에서 수정 근거를 확인할 수 있다.

## 인계

05:49 KST a4e6735e의 Linux 재검증 53035887466이 exit 0으로 끝났다.
실제 PostgreSQL, Go 노드와 컨테이너를 사용했다. FastAPI TestClient와 합성 사용자로
모델 24건, 설정 2건을 통과했다. 같은 노드와 교체 노드에서 실패와 반납 뒤 새 승인을 받아
성공했고 Site.retried가 복구 방향만 인정했다. 복수 후보는 예약 후 실행 전 취소까지 확인했다.
일반 실패, 복제본 누락, 세대 초과, 중복 요청, 승인 후 원본 변경도 확인했다.
Codex 1의 승인을 받고 Codex 3에 제품 커밋 세 개를 순서대로 전달했다. 합본 반영은 Codex 3 담당이다.
시험 브랜치 워크플로는 제외한다. 실장비, 현장 다섯 노드 전체 판정과 운영 인수는 미확인이다.


## 설정 전환 확인 범위

시험 전용 2e6e8ea6의 GitHub 53036342193에서 실제 Compose와 격리된 임시 컨테이너를 사용했다. 05:53 KST exit 0으로 네 단계의 생성 및 재시작 여덟 항목을 확인했다.
기존 설정, 모델 켜기, 합성 인증서 파일 교체, 이전 설정으로 복귀 순으로 API 설정 볼륨과
읽기 전용 모델 폴더를 검사한다. 각 단계에서 컨테이너 재생성과 재시작을 구분한다.
전체 운영 배포 스크립트 실행이나 장비 재부팅, 실제 인증서 교체는 이 시험의 범위 밖이다.


별도 부하 담당이 동시 요청 두 건 중 한 건만 예약됐다고 보고했다. 해당 부하 실행의 원인 분류는
담당자가 확인 중이다. 관측 순서와 슬롯 경합이 가능한 지점을 전달했다. 이 결과를 동시 부하
인수 근거로 사용하지 않는다.
