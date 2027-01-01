---
doc_id: "FOUNDING-PREPARE-20270102"
title: "창설 준비와 조립 명령의 합성 검증"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2027-01-02"
source_of_truth: "docs/vault"
---

# 창설 준비와 조립 명령의 합성 검증

2027-01-02 02:13~02:30 KST · task_6c5665e88f99 · Codex · 독립 검토 배정은 총괄 담당. feat/codex/founding-prepare, 기준 8c139864, 코드 4f9bde33960e17276e78ca5775b434b330acc441. INDEX-PROGRESS-001 1.0.389, WORKBOARD-CODEX-001 1.0.350, GUIDE-001 1.1.0, ADR-INDEX-001 1.37.0, GOV-AGENT-001 1.1.3, GOV-GIT-001 1.1.4. agent-delivery와 core-reliability 1.0.0. 총괄의 후보 19 차단 4번 배정이다.

기존 파일럿 미커밋 세 파일은 총괄 지시에 따라 외부 패치와 해시로 보존했다. 임시 기준 원본에 적용해 세 파일 모두 바이트 일치를 확인한 뒤 그 세 파일만 복원했다. git status --short --branch 종료 0, 변경 없음. 후보 가지는 변경하지 않았다.

기존 prepare-worker.sh는 설치 자료를 먼저 요구하고 키를 재사용한다. 새 도구는 로컬에서 서버·서명 키, 노드 신원과 CSR을 생성한다. 증거 확인, 설치, 임시 이력, 계획, 조립과 switched 승계를 분리했다. 배치는 docs/founding-prepare.md에 기록했다. 기존 제품 검사와 발급 도구는 변경하지 않았다.

Windows PowerShell, Python 3.10, cryptography 49.0.0, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1. 각 명령의 종료 코드를 확인했다.

- python -m pytest -q --import-mode=importlib tests/test_founding_prepare.py -x --tb=short 종료 0, 7건. 임시 발급, 봉인, 본 발급, read_approval과 switched 승계 및 누락·실패 거절. 최초 시험의 예약 원장 오류는 합성 실행 파일을 원장 디렉터리 밖에 준비해 해결했다.
- python -m pytest -q --import-mode=importlib tests/test_single_founding_issuance.py tests/test_founding_issuance.py -x --tb=short 종료 0, 121건.
- git diff --cached --check 종료 0. 구현 커밋 종료 0. 시간 측정 담당에게 코드와 사용법을 전달했다.

DB 행과 소켓, OS 경로 보호는 시험 대역이다. 실제 인증서와 장비, Windows ACL, Linux 배포, 백업·복원 실행과 운영 인수, begin 거래 및 현장 경과 시간은 확인하지 않았다. 실제 복원 결과가 없으면 증거 생성이 중단된다. 푸시 금지로 원격 CI ID는 없다. 공유 vault 동기화는 적용하지 않았다. 다음 행동은 총괄이 이 커밋을 독립 검토하고 격리 시험에 연결하는 것이다.