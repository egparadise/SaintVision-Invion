---
doc_id: "OPS-INTRANET-HTTPS-CA-001"
title: "사내 HTTPS CA 오프라인 루트 운영 절차"
version: "1.3.1"
status: "review"
author: "Claude"
updated: "2026-12-30T11:35:00+09:00"
source_of_truth: "Git"
---

# 사내 HTTPS CA 오프라인 루트 운영 절차

`tools/intranet_pki.py`로 `sv.lan` HTTPS 인증서를 발급하고 폐기 목록(CRL)을 게시하는 절차다.
운영 CA는 아직 만들지 않았다. 소유자가 보관 책임자를 정하고 승인한 뒤에 실행한다.

Node mTLS CA에는 적용하지 않는다. 이 CA를 Node 신뢰 묶음에 넣지 않으며, Node 절차는
[[사내망_PKI_LAN_pilot_운영절차_Codex]] §2.2를 따른다.

## 1. 구성

| 구분 | 두는 곳 | 하는 일 | 유효기간 |
|---|---|---|---|
| 루트 CA | 오프라인 매체. 필요할 때만 연결 | 중간 CA 서명, 루트 CRL 서명 | 10년 |
| 중간 CA | 온라인 발급 PC | 서버 인증서 발급, CRL 서명 | 3년 |
| 서버 인증서 | 각 서비스 | TLS | 90일 |
| 루트 CRL | 게시 서버 두 대 | 중간 CA의 폐기 상태 | 180일 |
| 발급 CRL | 게시 서버 두 대 | 서버 인증서의 폐기 상태 | 7일 |

- 루트와 중간 CA는 `sv.lan`과 도구에 정한 사내 주소 대역 밖의 이름을 보증할 수 없다.
- 중간 CA와 서버 인증서에는 CRL 주소 두 개가 들어간다. **발급 뒤에는 바꿀 수 없으므로** 먼저
  주소를 확정한다. 서로 다른 PC여야 하고 `http://`만 쓴다. Windows는 HTTPS로 CRL을 받지 않는다.
- 사내 DNS가 없는 동안에는 이름 대신 고정 IP 주소를 쓴다.
- **CRL이 만료되거나 두 주소가 모두 응답하지 않으면 Windows는 접속을 거절한다.** 폐기 검사를
  끄지 말고 CRL을 복구한다.

## 2. 개인키 암호화와 보관

두 CA의 개인키는 암호화된 PKCS#8로 저장된다. 암호는 도구가 256비트 난수로 만들어 지정한 새
파일에만 쓰고 화면에는 출력하지 않는다. 암호 파일을 CA 디렉터리 안에 두려고 하면 도구가 거절한다.

| 자료 | 보관 | 사본 |
|---|---|---|
| 루트 키 | 암호화한 NTFS 매체 A. 잠금 보관함 | 같은 내용의 매체 B를 다른 장소에 |
| 루트 키 암호 | 매체 A·B와 다른 매체 C. 다른 보관함 | 봉인한 사본 1개 |
| 중간 CA 키 | 발급 PC의 CA 디렉터리. 운영 계정·SYSTEM·Administrators만 접근 | 암호화 백업 |
| 중간 CA 키 암호 | 발급 PC의 다른 디렉터리. 가능하면 다른 볼륨 | 키 백업과 분리 |
| 서버 개인키 | 해당 서버에만. **암호화되지 않으므로** 전달 후 발급 PC의 출력 폴더를 지운다 | 만들지 않고 재발급 |

- 매체 A와 B, 암호 매체 C, 봉인한 암호 사본은 서로 다른 곳에 둔다. 마지막 번호와 해시를 적은 기록은 매체와 함께
  두지 않는다. 함께 있으면 매체와 같이 옛 상태로 돌아가거나 없어진다.
- 키와 암호를 두 사람이 나눠 보관하는 것이 원칙이지만 **지금은 운영 인원이 소유자 한 명이라 지킬 수 없다.**
  장소를 나누는 것으로 분실과 도난은 줄지만, 소유자 본인의 실수나 단독 행동은 막지 못한다.
- 중간 CA 암호는 매일 CRL을 갱신하는 계정이 읽어야 한다. 같은 PC에 키와 암호가 함께 있으므로
  PC가 침해되면 중간 CA도 침해된 것으로 본다. 디스크 암호화를 켠다.
- 매체는 NTFS여야 한다. FAT 계열은 접근 권한을 적용할 수 없어 도구가 중단한다.
- 결과의 `passphraseOnSeparateVolume`이 `false`이면 키와 암호가 같은 볼륨에 있다는 뜻이다. 루트에서
  `false`이면 그 루트를 쓰지 말고 다시 만든다. 이 값은 매체를 실제로 분리했는지까지 알려 주지 않는다.
- 비밀값은 Git, 메신저, 작업 기록에 넣지 않는다. 기록에는 공개 SHA-256만 남긴다.

## 3. 처음 만들기

`E:`는 루트 매체, `F:`는 루트 암호 매체, `D:\pki`는 발급 PC의 비공개 위치다. `<게시 서버 1>`과
`<게시 서버 2>`는 확정한 고정 IP 주소로 바꾼다. 오프라인 단계는 네트워크를 끊은 PC에서 한다.

```powershell
# 1. 오프라인: 루트 생성. 출력의 certificateSHA256, crlNumber, crlSHA256과 시각을 종이에 적는다.
python tools/intranet_pki.py --ca-dir E:\sv-root init-root `
  --password-file F:\sv-root.pass `
  --crl-url http://<게시 서버 1>/crl --crl-url http://<게시 서버 2>/crl

# 2. 발급 PC: 중간 CA 키와 요청서 생성. 출력의 requestSHA256을 종이에 적는다.
python tools/intranet_pki.py --ca-dir D:\pki\issuing init-issuing `
  --password-file D:\pki-secret\issuing.pass

# 3. 오프라인: ca-request.pem만 옮겨 와 서명한다.
python tools/intranet_pki.py --ca-dir E:\sv-root sign-issuing `
  --request G:\ca-request.pem --request-sha256 <2단계 값> `
  --output G:\transfer --password-file F:\sv-root.pass `
  --last-crl-number <기록한 번호> --last-crl-sha256 <기록한 해시> --recorded-at <기록한 시각>

# 4. 발급 PC: transfer 폴더(공개 파일 3개)를 받아 설치한다.
python tools/intranet_pki.py --ca-dir D:\pki\issuing install-issuing `
  --transfer G:\transfer --root-sha256 <1단계 값> `
  --password-file D:\pki-secret\issuing.pass
```

루트에서 서명하는 명령은 `sign-issuing`, `revoke-manual`, `refresh-crl-manual`이다. 실행할 때마다 출력의 `crlNumber`와
`crlSHA256`, 시각을 §4.3의 독립 기록과 S01 카드에 남기고, 다음 실행 때 독립 기록의 값을 §4.2의 세 값으로 넣는다. 루트를
처음 만들 때와 루트 CRL을 갱신할 때는 소유자가 **종이에도** 번호와 해시의 앞 8자리, 뒤 8자리를 적는다. 매체의 마지막 CRL과 정확히 같아야
서명한다. **매체의 값을 읽어 그대로 넣으면 검사가 의미 없다.** 루트를 만든 직후의 첫 `sign-issuing`에는 1단계 출력의 값을
쓰고, **루트 매체의 사본은 첫 서명이 끝난 뒤에 만든다.**

루트 매체를 다시 꺼낼 때는 매체가 최신인지 먼저 확인한다.

1. 같은 날 발급 PC에서 `check-expiry --published`를 실행한다. 두 게시 서버의 루트 CRL이 정상이어야 한다.
2. 출력의 `lastPublished.root`에 있는 번호, 해시를 독립 기록, S01 카드, 종이와 비교한다. 번호가 줄었거나 하나라도
   다르면 멈춘다. 모두 같으면 이번 확인을 독립 기록에 덧붙이고, 그 줄을 오프라인 PC로 옮긴다. 기록은 2일 동안만
   쓸 수 있다.
3. 오프라인 PC에서 옮겨 온 해시의 앞뒤 8자리를 종이와 다시 맞춰 보고, 그 세 값으로 서명한다. `older than the recorded`로 거절되면 옛 매체다. 다른 매체를 쓴다.
4. 새 루트 CRL을 `install-root-crl`로 설치하고 두 서버에 게시한 뒤, 새 번호와 해시를 기록한다.
5. 나머지 매체에도 같은 내용을 복사한다. 두 매체의 번호가 같은지 `check-expiry`로 확인하고 따로 보관한다.

명령이 서명한 뒤 출력 전에 멈추면 매체의 번호가 기록보다 1 클 수 있다. 소유자가 직전 실행이 중단된 것을
확인하고 사유를 적은 뒤, 매체의 번호와 해시를 새 기록으로 삼아 다시 실행한다. 중단된 적이 없으면
진행하지 말고 조사한다.

`sign-issuing`이 중간에 멈추면 새 `--output`으로 같은 명령을 다시 실행한다. 같은 요청에는 이미 서명한
인증서를 그대로 내준다(`alreadyIssued: true`). 새 중간 CA가 필요하면 새 키와 새 요청을 만든다.

루트나 중간 CA의 유효기간이 지났거나 확장 항목이 정해진 형식과 다르면 서명, 설치, 서버 인증서 발급을 모두
거절한다. BasicConstraints, KeyUsage, NameConstraints가 critical이 아니어도 거절한다. 중간 CA는 루트보다 오래 유효할 수 없다.

두 SHA-256은 파일과 다른 경로로 전달해야 바꿔치기를 막을 수 있다. 끝나면 루트 매체를 분리하고,
사본 매체로 `check-expiry`가 실행되는지 확인한 뒤 각각 보관한다.

## 4. 발급·게시·폐기

### 4.1 평소

```powershell
# 서버 인증서 발급. 발급 목록에 기록된 뒤에만 파일이 나온다.
python tools/intranet_pki.py --ca-dir D:\pki\issuing issue-server `
  --hostname idp.sv.lan --address <로그인 서버 주소> `
  --output D:\pki-out\idp --password-file D:\pki-secret\issuing.pass

# 발급 CRL 갱신. 매일 무인으로 실행한다.
python tools/intranet_pki.py --ca-dir D:\pki\issuing refresh-crl `
  --password-file D:\pki-secret\issuing.pass

# 폐기
python tools/intranet_pki.py --ca-dir D:\pki\issuing revoke `
  --certificate D:\pki\issuing\ledger\issued\<일련번호>.pem `
  --reason key-compromise --password-file D:\pki-secret\issuing.pass
```

1. **첫 인증서를 발급하기 전에** `publish` 폴더의 파일을 두 게시 서버에 올린다. CRL 두 개는 DER
   형식이고, `sv-https-crls-g2.pem`은 `curl --crlfile`용으로 두 CRL을 합친 것이다.
2. `refresh-crl`과 `revoke`는 **두 게시 서버가 모두 응답하고, 두 곳의 파일 세 개가 발급 PC의 마지막 파일과 똑같을 때만**
   서명한다. CRL의 서명과 번호도 확인한다. 하나라도 다르거나 응답이 없으면 새 목록을 만들지 않고 종료 코드 `1`로 끝난다.
   이 확인을 끄는 옵션은 없다.
3. `refresh-crl`이 실패하면 CA 디렉터리의 `crl-refresh-status.json`에 이유가 남고, `check-expiry`가 `daily CRL refresh`를
   `failed`로 표시한다. 다음 무인 갱신이 성공할 때까지 지워지지 않는다. 실행 자체가 없어도 26시간 뒤 `overdue`가 된다.
   매일의 순서는 **게시 → 갱신 → 다시 게시 → 확인**이다. 먼저 게시하면 전날 게시가 실패했어도 스스로 회복된다.
   게시 작업은 서버에 있는 것보다 번호가 작은 목록으로 덮어쓰지 않아야 한다.
4. 갱신이나 폐기 뒤에는 `publish`를 두 서버에 다시 복사하고 `check-expiry --published`로 확인한다.
5. Windows는 받은 CRL을 만료 시각까지 저장해 둘 수 있다. 따라서 폐기가 모든 PC에 적용되기까지 **최대
   7일**이 걸릴 수 있다. 키가 유출됐으면 폐기와 함께 서버 인증서를 즉시 교체한다.
6. 폐기 결과의 `inIssuanceLedger`가 `false`이면(종료 코드 `3`) 폐기는 됐지만 발급 목록이 손상됐거나 목록에
   없는 인증서가 발급된 것이다. 중간 CA 침해 가능성을 조사한다.
7. 중간 CA를 폐기할 때는 오프라인에서 `--ca-dir E:\sv-root`와 §3의 확인 순서로 `revoke-manual`을 실행하고, 새 루트
   CRL을 `install-root-crl`로 설치해 게시한다.

### 4.2 예외: 소유자가 직접 서명

한 서버를 제때 살릴 수 없을 때만 쓴다. 자동 작업에 넣지 않는다.

```powershell
python tools/intranet_pki.py --ca-dir D:\pki\issuing refresh-crl-manual `
  --password-file D:\pki-secret\issuing.pass `
  --last-crl-number <기록한 번호> --last-crl-sha256 <기록한 해시> --recorded-at <기록한 시각, 예: 2027-01-05T09:00:00+09:00>
```

폐기는 `revoke-manual`에 `--certificate`와 `--reason`을 더한다.

1. 세 값은 **§4.3의 독립 기록**에서 가져온다. CA 디렉터리나 게시 서버에서 읽어 넣지 않는다. S01 카드의 값과 비교해
   **두 기록이 다르면 진행하지 않는다.** 도구는 두 기록을 비교하지 않으므로 소유자가 직접 확인한다. 번호나 해시가 마지막 서명과
   다르거나 기록이 2일을 넘었으면 거절한다. **번호가 가장 큰 기록**을 쓴다.
2. 응답하는 서버가 있으면 이 명령도 읽는다. 더 새것이거나, 같은 번호인데 내용이 다르거나, 이 CA의 서명이 없으면 거절한다.
3. 소유자가 승인 시각, 이유, 꺼진 서버, 사용한 기록, 새 번호와 해시를 독립 기록과 S01 카드에 남기고 살아 있는 서버에 게시한다.
4. 기록이 없는데 급히 폐기해야 하면 해당 서비스를 멈추거나 인증서를 교체하고, 서버를 살린 뒤 `revoke`한다.

**두 사람 승인과 다른 점.** 두 사람이 승인하면 한 사람의 실수나 단독 행동을 다른 사람이 막는다. 지금은 운영 인원이 소유자
한 명이라 그렇게 할 수 없어, **소유자 승인과 독립 기록 대조로 대신한다.** 이 방식은 옛 백업으로 되돌린 것과 값을 잘못 넣은
것은 막는다. 소유자가 기록을 잘못 남기거나 일부러 바꾸는 것은 막지 못한다. 도구는 승인 여부를 확인하지 않는다. 운영 인원이
늘면 두 사람 승인으로 바꾼다.

### 4.3 독립 기록과 S01 카드

| 기록 | 두는 곳 | 쓰임 |
|---|---|---|
| 독립 기록 | **독립 기록 PC**. CA 발급과 목록 게시를 모두 맡지 않는 PC | 수동 명령에 넣는 값 |
| S01 카드 | 운영 화면을 띄우는 PC | 사람이 매일 보는 같은 값 |
| 종이 | 소유자. 루트 매체와 다른 곳 | 루트를 만들거나 루트 CRL을 갱신할 때의 번호, 해시 앞뒤 8자리 |

- S01 카드의 PC가 게시 서버를 겸하면 그 PC를 옛 백업으로 되돌릴 때 카드의 기록도 함께 돌아간다. 그래서 카드만으로는
  독립 기록이 되지 않는다.
- 독립 기록은 번호, 해시, 기록 시각을 **덧붙이기만 하는 파일**이다. 이전 줄을 고치거나 지우지 않는다. 이 PC를 백업에서
  되돌렸으면 S01 카드, 종이와 비교하기 전에는 쓰지 않는다.
- 매일 `check-expiry --published` 출력의 `lastPublished`에서 `issuing`과 `root`의 번호, 해시, `recordedAt`을 두 곳에 남긴다. 이 값은
  게시 서버에서 읽은 목록이 발급 PC와 같을 때만 나온다. 비어 있으면 기록하지 말고 실패로 표시한다.
- **서명하고 게시할 때마다 바로 한 번 더 남긴다.** 폐기한 뒤 기록하기 전에 발급 PC와 게시 서버가 모두 되돌아가면, 그
  폐기는 기록에 없어 찾을 수 없다.
- 이전 기록보다 번호가 작거나, 같은 번호인데 해시가 다르거나, 두 기록이 서로 다르면 실패로 표시하고 원인을 찾는다.
- 독립 기록 PC에 쓰는 방법과 권한은 로그인 서버 이전 준비물에서 정한다. 아직 설치하지 않았다.

## 5. 만료 전 확인

```powershell
python tools/intranet_pki.py --ca-dir D:\pki\issuing check-expiry --published
```

개인키나 암호를 읽지 않는다. 종료 코드는 `0` 정상, `3` 조치 필요, `1` 확인 자체 실패다. **0이 아니면
모두 알린다.** 매일 실행하고, 발급 PC가 꺼지면 알림도 멈추므로 다른 PC에서도 실행 여부를 감시한다.

| 대상 | 알림 시점 | 할 일 |
|---|---|---|
| 발급 CRL | 3일 전 | `refresh-crl` 후 게시 |
| 루트 CRL | 30일 전 | §3의 확인 순서로 루트 매체에서 `refresh-crl-manual`, 발급 PC에서 `install-root-crl`, 게시 |
| 서버 인증서 | 30일 전 | 새 출력 폴더로 `issue-server`, 서비스 교체 |
| 루트·중간 CA | 180일 전 | 새 CA 준비와 신뢰 배포 |

게시본 상태 `outdated`는 게시 서버에 옛 CRL이 있다는 뜻이고, `unreachable`은 접속 불가,
`invalid`는 다른 파일이거나 서명이 맞지 않는다는 뜻이다. `rolled-back`은 반대로 **발급 PC가 게시본보다
오래됐다**는 뜻이며 §7의 복구를 먼저 한다.

| 항목 | 상태 | 뜻 |
|---|---|---|
| `daily CRL refresh` | `failed` | 무인 갱신이 거절됐거나 실패했다. `detail`의 이유를 해결하고 게시한 뒤 `refresh-crl`을 실행한다 |
| `daily CRL refresh` | `overdue` | 마지막 서명 뒤 26시간이 지났다. 예약 작업을 확인한다 |
| `daily CRL refresh` | `invalid` | 실행 결과 파일이 손상됐다. `refresh-crl`을 다시 실행한다 |
| `CRL bundle` | `outdated`, `invalid` | PEM 묶음이 두 CRL과 다르거나 없다. `refresh-crl`을 다시 실행한다 |
| `revocation registry` | `outdated` | 폐기를 기록했지만 CRL에 서명하지 못했다. `refresh-crl`을 실행한다 |
| `revocation registry` | `invalid` | 폐기 기록이 없어졌거나 바뀌었다. §7의 복구를 한다 |
| `issuance ledger` | `unfinished` | 발급이 중간에 멈췄다. 다음 발급 때 목록이 완성된다 |
| `issuance ledger` | `invalid` | 발급 목록이나 보관한 인증서가 바뀌었다. 백업에서 복원할 때까지 발급이 멈춘다 |

만료 시각은 목록에 적힌 글자가 아니라 보관한 인증서에서 읽는다.

### 5.1 복구할 시간

발급 CRL은 서명할 때부터 7일 유효하고 매일 갱신한다. 마지막으로 성공한 갱신과 게시를 0일로 두고, 그 뒤 게시 서버 한
대가 꺼져 계속 돌아오지 않는 경우다.

| 시점 | 일어나는 일 | 로그인 |
|---|---|---|
| 1일 | 무인 갱신이 거절되고 경보가 남는다. S01을 하루 한 번 보면 늦어도 2일에 안다 | 됨 |
| 3일 | 복구 여부를 정한다. 어려우면 이날 §4.2로 갱신한다. 새 목록은 다시 7일 유효하다 | 됨 |
| 4일 | 만료 3일 전 경고. 로그인 이전 준비물의 앱 서버 갱신은 남은 시간이 72시간 이하인 목록을 받지 않는다 | 됨 |
| **7일** | 아무것도 하지 않으면 목록이 만료된다. Windows와 `--crlfile`을 쓰는 앱 서버가 접속을 거절한다 | **막힘** |

- 첫 실패부터 만료까지 6일이다. 알아차리는 데 하루가 걸려도 **5일**이 남는다. 다시 켜고 게시한 뒤 갱신하는 일은 하루
  안에 끝낼 수 있으므로 7일이면 충분하다. 단, S01을 5일 넘게 아무도 보지 않으면 그 여유가 사라진다. 긴 연휴에는 대신 볼
  사람을 정한다.
- 게시 서버 한 대가 며칠 꺼진 것만으로는 로그인이 막히지 않는다. 남은 한 대가 유효한 목록을 준다. **7일째까지 무인
  갱신도 수동 갱신도 없을 때** 막힌다.
- 두 대가 모두 꺼지면 목록을 저장해 두지 않은 Windows는 바로 거절한다. 저장한 PC도 7일을 넘기지 못한다. 로그인
  서버가 있는 PC가 꺼지면 목록과 관계없이 로그인할 수 없다.
- 하루 한 번의 기록은 2일 동안만 쓸 수 있다. 한 대라도 살아 있으면 기록을 계속 새로 남길 수 있지만, 두 대 모두 2일을
  넘겨 꺼져 있으면 한 대를 먼저 살려야 한다.
- 루트 CRL은 180일 유효하고 30일 전부터 경고한다. 루트 매체를 꺼내 갱신할 시간이 30일이다. 루트 CRL이 만료돼도 접속이
  거절된다.

## 6. Linux와 컨테이너

OpenSSL을 쓰는 프로그램은 기본값으로 폐기를 검사하지 않는다. 접속 성공만으로 "폐기 확인 통과"라고 적지
않는다. 검사가 필요한 작업은 게시된 PEM을 받아 `curl --cacert <루트> --crlfile <PEM>`처럼 직접 지정하고,
받지 못하면 접속도 실패로 처리한다. `openssl verify -crl_download`는 꺼진 서버에 60초 넘게 재시도하는 것을
확인했으므로 자동화에 쓰지 않는다.

## 7. 백업과 복구

- 발급 PC의 CA 디렉터리는 발급이나 폐기 뒤마다 백업한다. 특히 `ledger`는 다시 만들 수 없다.
- 폐기 기록이 없거나 오래됐으면 도구는 새 CRL에 서명하지 않는다. 두 게시 서버와 백업에 있는 CRL 중 **번호가
  가장 큰 것**으로 복구한다. 이 명령은 폐기 항목을 더하기만 하며 개인키를 쓰지 않는다.

  ```powershell
  python tools/intranet_pki.py --ca-dir D:\pki\issuing recover-revocations --crl <가장 최신 CRL>
  ```

  읽을 수 없는 기록은 `revocations.damaged-…`로 남긴다. 아직 게시하지 못한 폐기가 있었다면 다시 `revoke`한다.
  현재 CRL이 만료되기 전에 끝내야 한다.
- 발급 PC 전체를 오래된 백업으로 되돌렸으면 백업 뒤에 발급한 인증서는 목록에 없다. 서비스의 인증서를 모아
  대조하고, 목록에 없는 것은 재발급한 뒤 폐기한다. **발급 목록과 서명된 확인값을 함께 되돌린 것은 도구가
  찾지 못한다.**
- `crl-number`나 CRL 파일이 없을 때도 1부터 다시 시작하지 말고 같은 명령으로 복구한다.
- 루트 매체 A를 잃으면 B로 새 사본을 만든다. 키와 암호가 함께 유출됐으면 새 루트를 만들고 모든 PC의 신뢰를
  바꾼다.

## 8. 기존 CA

9월에 만든 HTTPS CA(`saintvision-intranet-https-pki:2`)는 CRL 주소와 발급 목록이 없어 새 인증서를
발급할 수 없다. 기존 인증서의 `revoke`와 `refresh-crl`은 그대로 동작한다. `init` 명령은 루트 키를
온라인에 두므로 없앴다.
