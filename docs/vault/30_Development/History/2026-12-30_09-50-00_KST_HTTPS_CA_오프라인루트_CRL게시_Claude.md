---
doc_id: "HISTORY-HTTPS-CA-OFFLINE-ROOT-CRL-20261230"
title: "HTTPS CA에 오프라인 루트와 CRL 게시 기능 추가"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-30T09:50:00+09:00"
source_of_truth: "Git"
base_sha: "d3108025606f93cb303402676ca2da45286eab3c"
---

# HTTPS CA에 오프라인 루트와 CRL 게시 기능 추가

branch `agent/claude/intranet-pki-crl-public` · 앞선 검토 커밋을 하나로 합침

## 작업한 것

- `tools/intranet_pki.py`의 HTTPS CA를 오프라인 루트와 온라인 중간 CA로 나눴다. 새 명령은
  `init-root`, `init-issuing`, `sign-issuing`, `install-issuing`, `install-root-crl`, `check-expiry`다.
- 중간 CA와 서버 인증서에 HTTP CRL 주소 두 개를 넣고, 루트와 중간 CA에 `sv.lan`과
  도구에 정한 사내 주소 대역의 이름 제약을 넣었다. 발급 목록, CRL 번호, DER 게시본을 추가했다.
- 루트 키를 온라인에 만들던 HTTPS `init`은 없앴다. 9월에 만든 CA로는 새로 발급할 수 없고, 폐기와
  CRL 갱신은 계속된다.
- 운영 절차는 [[사내_HTTPS_CA_오프라인_루트_운영절차_Claude]]에 적었다.
- 카드 150 Evidence는 현재 도구 해시 두 값만 다시 고정했다. 과거 관측값은 바꾸지 않았다.

Node mTLS CA의 파일 구성, 인증서 확장, CRL, 결과값은 이전 도구와 같다. 이전 Git blob `ef10834d`를 직접
불러 비교하는 시험으로 확인한다. 암호 파일 위치를 거절할 때의 오류 문구만 바뀌었다.

## 확인한 것

Windows 11, CPython 3.14.7, cryptography 50.0.1, OpenSSL 3.2.3. 일회용 CA와 루프백 서버만 썼다.

| 상황 | Windows curl(Schannel) 기본 검사 | OpenSSL CRL 지정 검사 |
|---|---|---|
| 정상 | 통과 | 통과 |
| 첫 번째 주소만 중단 | 통과 | 해당 없음(파일 지정) |
| 서버 인증서 폐기 | 거절 | 거절 |
| 중간 CA 폐기 | 거절 | 거절 |
| 발급 CRL 만료 | 거절 | 거절 |
| 루트 CRL 만료 | 거절 | 거절 |
| CRL을 받을 수 없음 | 거절 | 거절 |
| 허용 범위 밖의 이름·주소 | 거절 | 거절 |

- `tests/test_intranet_pki_crl.py`: 52 passed.
- `tests/test_intranet_pki.py`: 8 passed. 커밋 뒤에 실행해야 해시 고정 시험이 맞는다.
- `tests/test_lan_pilot_multinode.py`: 38 passed, 3 skipped, 1 failed. 실패한
  `test_remote_database_scripts_are_valid_bash`는 이 PC의 WSL이 디스크 연결 오류로 시작하지 못해서다.
  같은 `prepare-pilot-database.sh` 문법 검사는 Git Bash에서 exit 0이다.

시험 중 발견해 반영한 것:

- Windows에서 다른 프로그램이 CRL 파일을 잠시 열고 있으면 교체가 실패한다. 최대 5초 재시도한다.
- `openssl verify -crl_download`는 꺼진 서버에 60초 넘게 재시도한다. 자동화에 쓰지 않도록 적었다.

## 미확인

- 루트를 Windows 신뢰 저장소에 설치한 상태의 기본 검사. 시험은 curl에 루트를 호출마다 지정했다. 신뢰
  저장소 변경이 금지돼 있어 전환 준비 단계에서 확인해야 한다.
- Linux에서의 시험 실행과 GitHub CI. Windows 시험은 Linux CI에서 건너뛴다.
- 실제 분리형 매체, 실제 게시 서버, `curl --crlfile`을 쓰는 Linux 갱신 작업.
- 브라우저의 동작.

## 다음 할 일

- 독립 검토자: 이 branch의 커밋을 검토하고 Linux에서 두 시험 파일을 실행한다.
- 소유자: 루트 키와 암호의 보관자, CRL 게시 서버 두 대의 주소를 정한다. 그 전에는 운영 CA를 만들지 않는다.
