---
doc_id: "CONTRIBUTION-ENROLLMENT-ERRORS"
version: "0.1.0"
title: "제공 폴더 첫 설치의 중단과 복구"
status: "review"
author: "Codex"
updated: "2027-01-01"
source_of_truth: "docs/vault"
---

# 제공 폴더 첫 설치의 중단과 복구

[[2027-01-01-contribution-enrollment]]의 보완 기록이다.

- 로컬 Python 3.10에서 제어 서비스 import가 StrEnum 부재로 exit 1이었다. GitHub의 Python 3.12 시험으로 분리했다.
- Codex 1은 5f792dae에서 기존 노드 정지와 제안서 기록 사이에 중단되면 취소를 못 하는 문제를 발견했다. 3a57f140은 제안서 없이 기존 서명 배치, 기동 전 유휴 기록, 채널을 대조한다. 등록 원본이 사라진 뒤에도 이전 노드를 복구하는 시험을 넣었다. GitHub 53034530821에서 통과했다.
- Codex 1은 3a57f140에서 새 작업 폴더에 감독 일시정지 표시를 만들기 전에 해당 표시를 요구하는 문제를 발견했다. 87084449에서 이전 감독의 중지·비활성화와 maintenance 표시, 설치된 서비스의 내용을 먼저 확인한 뒤 새 표시를 기록한다. 시험은 시스템 서비스 조회 결과와 경로를 대체하고 실제 일시정지 검사 함수를 사용한다.
