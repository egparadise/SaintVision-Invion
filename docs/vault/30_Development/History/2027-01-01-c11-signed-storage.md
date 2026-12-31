---
doc_id: "C11-SIGNED-STORAGE"
title: "후보 11 제공 폴더와 현장 인수 통합"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2027-01-01"
source_of_truth: "docs/vault"
---

# 후보 11 제공 폴더와 현장 인수 통합

2027-01-01 05:56 KST · Codex 3 · agent/codex/c11-signed-storage · 기준 d772d07c · 중간 합본 b898346262a64676e3f9813af9738e07d8a1e613. INDEX-PROGRESS-001 1.0.389, WORKBOARD-CODEX-001 1.0.350, GUIDE-001 1.1.0, ADR-INDEX-001 1.37.0, GOV-AGENT-001 1.1.3, GOV-GIT-001 1.1.4.

## 확인한 범위

- 42f0ce4b의 호스트 시험 53033791842에서 202건, 고정 저장 정책 1건, 관련 163건이 통과했다. Codex 1의 코드 승인은 결합 시험과 구분한다.
- 00d466d3에서 53034497631 웹 1,916건과 53034519232 브라우저 25건이 통과했다. 브라우저는 실제 서버와 Go를 사용하지만 고정 배치 교체는 포함하지 않는다.
- 최초 등록 87084449의 Linux 53035006920에서 74건과 별도 1건씩 두 묶음이 통과했다. 호스트와 활성화 전송부는 대역이다. AC-11 입력 5a4be908, AC-12 재대조 61420a88, 모델 설정 e43a8160, 기준 백업 a783f1b9를 합쳤다. 같은 장비의 다른 파일 시스템을 사용한 S12는 현장 외부 보관 증거로 쓸 수 없다.
- Windows Python 3.14의 일회용 PostgreSQL 16에서 pytest tests/test_release_sign_off.py tests/test_release_observation.py 25건 통과, 종료 0. 정책, S12 등록 검사와 서버 설정 검사 177건 통과, 7건은 권한과 이미지 조건으로 생략, 종료 0. 중간본에서 check_docs, check_ontology, sync_obsidian --check가 모두 종료 0이었다. 공유본에 쓰지 않았다.

## 결합 시험 중단과 다음 확인

53035175800 두 작업은 첫 전환 직후 폴더 등록에서 중단됐다. 53035576989의 공개 진단은 transition-pending이었다. 초기 전환을 닫아도 다음 갱신을 준비하려면 switched 상태가 필요하다. 0087의 ready 조건은 유지한다. 등록 담당이 완료된 마감 이력과 교체 증거를 연결하고 Codex 3이 5대 마감 후 교체, 인증서 교체 전후 중단과 재개, 새 채널의 서명 표본을 확인한다. 정식 검사와 운영 인수는 보류 중이다.
