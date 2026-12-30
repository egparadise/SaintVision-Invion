# 5대 노드 CA 교체안 R3 (독립 검토용)

문서 FLEET5-NODE-CA-R3 3.0.0 · 2026-12-30 KST · task_bd688fd3d2c7 · 기준 37660421c34e4bea43171cd5a0ac77c7559f52a7 · 복구 창이원 · 작성 Codex · Claude 검토 대기. 목적은 계정 로그인과 독립된 5대 인증 하트비트 복구다. 현재 결정은 준비·합성 시험까지이며 운영 권한은 HOLD / NOT_AUTHORIZED다.

[5대 배정과 과거 핀](plan.json) · [합성 예행](rehearse.py) · [발급 도구 시험](test_ceremony.py) · [R2 원본](../fleet5-authority-replacement-r2/instances/fleet5-nov18-ca-terminal-hold-r2.json)

## 운영자가 먼저 알아야 할 제약

12-30 09시 서빙 원장에서 PC2·3·4의 지문과 장비 파일이 일치했다. 리프는 11-09, CA는 11-14에 만료됐다. PC1·PC5의 ID는 예약 전까지 null이다. 넷째 offline 행은 실물 귀속이 불명확하다. 자동 재사용하지 않는다.

제품 기준 tools/lan_pilot.py의 prepare_fully_expired_leaf_rotation_recovery_batch는 저장된 caBundleSHA256과 입력 체인의 해시가 다르면 거절한다(2312~2316행). 과거 부분 배치·오프라인 승인도 요구한다. 이름에 fully-expired가 있어도 상위 CA 교체 명령으로 쓸 수 없다. 기존 state의 ca.pem·해시·journal을 수동 덮어쓰거나 DB 행을 직접 갱신하는 단계는 없다.

**운영 실행의 선행 작업**은 새 체인을 신뢰할 권한과 구 체인에서 새 체인으로 이동하는 serving 어댑터 검증이다. 현장 바이너리·정책 floor·파일 레이아웃에 대해 원본 상태 보존, 서명된 전후 핀, 구 체인 배제, 단일 writer, 장애 재개를 입증해야 한다. R3는 새 계약과 공개 증거·오프라인 발급·예행 도구다. 현장 어댑터의 배포·원자적 전환과 PostgreSQL 통합은 미검증이다. 해당 어댑터가 승인되기 전 A2부터 운영 실행을 보류한다. 합성 SQLite 시험은 제품 DB 통합 시험을 대신하지 않는다.

## 단계별 실행·검사·원복

아래 명령은 승인된 정비창에서 쓸 형식이다. 이번에는 표 아래 합성 시험만 실행했다. P는 검토된 제품 tools/lan_pilot.py, D는 이 문서의 디렉터리다. 명령 인자는 셸에서 각각 독립된 경로 인자로 전달한다. 새 체인 SHA-256과 예약 SHA-256은 소유자가 서명한 별도 승인 명세에서 가져온다.

| 단계·담당 | 사전 조건 및 실행 | 확인 명령·합격 | 중단·원복 |
|---|---|---|---|
| A0 창이원·DB 담당 | 쓰기 권한 단일화, 동일 epoch 확인. 운영 구성·정책 floor/서명·DB 일관 백업·실제 복구 증빙 확보. PC별 공개 CSR·기존 지문·공개키·서비스 바이너리 해시 고정 | 읽기 전용 트랜잭션에서 inv.nodes, inv.node_channels, inv.node_channel_audit, inv.project_nodes 조회. 기존 3개 v1·핀·endpoint와 plan.json 일치. 새 슬롯의 ID·주소 충돌 없음 | 달라지면 재조사. 배포 전이므로 원복 없음 |
| A1 PKI 담당 | 승인된 보관 방식에서 python ceremony.py root ROOT_DIR, 별도 발급 호스트에서 python ceremony.py issuer ISSUER_DIR. 공개 요청만 오프라인 루트로 이동. python ceremony.py sign-issuer ROOT_DIR request.pem 승인요청해시 승인루트DER지문 chain.pem | openssl req -in request.pem -verify -noout, openssl x509 -in root.pem -fingerprint -sha256 -noout, 두 명이 새 root·issuer 지문, pathLen 1/0, 만료·체인 순서(issuer → root)와 재해 복구를 대조 | 불일치 시 승인 중지, 생성물 격리·무효 처리. 기존 신뢰 유지 |
| A2 창이원·CP/노드 담당 | 새 공개 체인을 별도 비활성 디렉터리에 준비. 기존 CP 키 소유자가 CN=control-plane, 노드 키 소유자가 CN=각 기존 nodeId로 확장 없는 Ed25519 CSR에 서명. 키 외부 반출 금지 | python prepare_leaf.py CP 또는 2/3/4 CSR CHAIN ISSUER_KEY OUT 승인체인해시 --old-leaf OLD. 실제 인자는 slot 하나다. 현재 코드의 CP·노드 핀과 CSR 공개키 일치 검증. openssl verify -CAfile root.pem -untrusted issuer.pem -purpose sslclient CP.pem, 노드는 sslserver와 -verify_ip 해당주소 | 예상 핀·URI·IP·EKU·CA 유효기간이 다르면 설치 중단. 비활성 준비본 격리 |
| A3 PC2 → PC3 노드 → PC4 | 승인된 어댑터로 노드별 새 신뢰·리프와 서명 정책을 준비하고 해당 노드만 전환. PC3의 CP 클라이언트 키는 PC3 노드 키와 별도 | 노드의 실제 응답 DER 지문, 공개키 연속성, URI·주소, 바이너리·시작 영수증 확인. CP는 아직 일반 송신을 열지 않음 | 임의 재시작 금지. 설치 전 실패는 준비본 폐기 가능. 설치 후 불명확하면 해당 채널 격리 |
| A4 채널 담당 | 기존 제품의 stage-leaf-rotation-batch --bundle B --node-receipt R 및 services/control-plane/src/inv/node_channels.py의 provision_channel(expected_version) 사용. 새 CA 어댑터에서 이 제품 경로를 호출하도록 통합 검증 | 버전·구 지문 확인 후 CAS. 각 노드 새 버전=직전+1, 새 DER 핀·endpoint·감사 행이 같은 트랜잭션 결과와 일치. 재시작 때 정확한 postimage+audit만 기처리 인정 | 구 상태와 새 상태 둘 다 아니면 HOLD. 이전 버전 직접 복원 금지 |
| A5/A6 CP 담당 | 세 노드 모두 stage 완료 후 새 정책 서명·floor 게시, 단일 CP를 새 체인·CP 클라이언트 리프로 전환. 기존 commit-leaf-rotation-batch --bundle B --output OUT 경로의 사전·사후 조건을 승인 어댑터에서 확인 | CP 기동 설정·서명된 정책 digest, 새 CP의 clientAuth·URI·공개키 확인. 각 노드가 새 CP만 허용하는지 양방향 시험. 이전 CA는 검증용 기록으로만 보존 | 부분 적용 시 두 CP 동시 쓰기 금지. 가능한 경우 **유효한 새 체인**의 직전 승인 구성과 더 높은 버전으로 보상. 없으면 offline 유지·창이원 인계 |
| A7 기존 3대 | 동일 tenant·epoch에서 장비→CP, CP→장비 인증, 잘못된 peer 거절 확인 | 읽기 전용으로 장비별 heartbeat_at·received_at이 새로 증가하고 핀·버전·상태가 일치하는지 연속 확인. readyz만으로 완료 처리하지 않음 | 한 대라도 실패하면 신규 등록 중단 |
| E0~E5 PC1 .13 → PC5 .74 | ctx_ea0d97118313 담당. A7 후 한 대씩 실물 소유 확인, 제품 상태에서 새 ID 예약, 새 키는 해당 장비 안에서 생성. 예약 명세 pc/ip/nodeId/tenant/epoch/csrSHA256와 검토자 서명 전달. PC5는 제어 역할과 별도 키·포트·디렉터리 사용 | python prepare_leaf.py 1 또는 5 CSR CHAIN ISSUER_KEY OUT 승인체인해시 --reservation FILE --approved-reservation-sha256 HASH. 검증된 리프와 체인을 준비. 제품 enroll --csr CSR --ca-key ISSUER_KEY --ca-key-password-file PASS --ca-chain CHAIN 사용 전 아래 유효기간·state 제약 확인. fresh 채널 expected_version=0, 재실행 시 동일 핀만 인정. 각 장비 첫 mTLS·첫 두 개의 증가한 heartbeat·지문·주소·감사 행을 인계 | 중복 ID·주소·과거 핀·다른 CSR·PC3/PC5 역할 혼동 시 중단. 신규 채널 결함은 제품 revoke-node-certificate 경로로 정확한 대상 확인 후 격리. 예약/감사 행 삭제·재할당 금지 |

생성 파일의 개별 리프와 중간 CA는 PEM 단위로 분리해 검사한다. 기존 enroll은 이미 할당된 nodeId에 대한 CSR을 받으며 새 노드 전체를 예약하는 API는 아니다. tools/lan_pilot.py의 주소 추가·예약 경로는 기존 ID 보존을 전제로 한다. live state에 init을 다시 실행하지 않는다. 예약·초기 공개 리프를 제품이 읽는 경로에 안전하게 전달할 어댑터와 동시 등록 차단을 독립 검토한다. P의 사용 형식은 python P --state 승인경로 SUBCOMMAND ...이다. 장비 담당은 성공·실패 시각, 공개 지문·nodeId·epoch, 채널 버전과 인증 하트비트만 회신한다. 키·암호는 전달하지 않는다.

## 수명·경보·보관

- 루트 CA 총 유효기간 365일, 발급 CA 최대 365일이며 루트 만료를 넘지 않는다. 45일 전 경고, 30일 전 후속 CA 준비·복원 시험, 이전 창 확정. 제품 파일럿 기본 ca_pair는 7일이므로 장기 운영 기간에는 외부 Ed25519 root(pathLen 1) + issuer(pathLen 0)를 사용한다.
- 노드·CP 리프 총 유효기간은 최대 518,400초(6일)다. tools/lan_pki.py issue와 R2 검사기의 LEAF_MAX_SECONDS에 맞춘다. 발급 도구의 5분 backdate를 포함하기 위해 인자로 518,100초를 준다. 기본 enroll은 6일에 backdate를 더하므로 실제 notBefore~notAfter가 상한을 넘을 수 있다. 위 사전 발급 리프를 검증해 기존 enroll의 동일 공개키 기존 리프 경로로 공급한 뒤 핀을 재검사한다. 상한을 넘으면 HOLD.
- 리프 잔여 72시간에 갱신 시작, 24시간에는 긴급 경보. 정책 총 48시간, 잔여 24시간에 재발행, 12시간 긴급. 24시간 관측은 시작 시점에 전 장비의 리프/정책 잔여 시간이 관측 시간과 안전 여유를 모두 초과해야 한다. 정책 갱신도 관측 중 정상 작동하는지 확인한다. 평상시 유효한 체인의 갱신은 prepare-leaf-rotation-batch → stage → commit 방식이다.
- 승인 후 매시간 python expiry.py --chain CHAIN --leaf CP --leaf PC2 ... --policy-expiry 서명검사된UTC만료 를 실행한다. 실제 인자에는 5대 전부 포함. 종료 1은 당직과 창이원에게 갱신 요청, 2는 즉시 호출·신규 관측 중단이다. 인증된 정책에서 가장 이른 만료를 취하고 누락된 장비·스케줄 중단도 외부 감시에서 경보한다. 기존 노드 시계 변경은 복구 수단에 포함하지 않는다.
- USB형은 암호화된 오프라인 USB에 루트 PKCS#8을 저장하고 복구 USB를 봉인·분리한다. 금고형은 별도 오프라인 암호화 저장소/백업에 같은 형식을 저장한다. 발급키는 각각 별도 보안 볼륨, 암호는 별도 접근수단으로 보관한다. ACL·장치 잠금·암호화 여부를 확인한 뒤 도구 실행. USB라는 이유만으로 평문을 허용하지 않는다. 생산에서는 루트와 발급키에 서로 다른 암호를 사용한다. 창이원과 지정 대리인이 복구본의 공개 지문 일치를 입증한다. 제품이 요구하는 임시 암호 파일은 제한된 런타임 경로에만 제공한다. 발급 CSR digest·일련번호·DER 지문·유효기간·승인자·폐기 및 유출 이력은 접근 통제된 별도 원장에 남긴다.
- 로그인 CA 워커의 tools/intranet_pki.py는 읽기만 했다. 암호화 PKCS#8·공개 지문·파일 접근권·CRL 검증 아이디어는 재사용할 수 있다. 로그인용 도메인 제약·신뢰 묶음·키는 노드 SPIFFE 신원과 별도다.

## 합성 결과와 남은 검토

python rehearse.py 및 python test_ceremony.py를 Windows에서 순차 실행했다. 실제 TLS로 합성 CP·노드 5쌍의 양방향 확인, 3회 기존 키 회전·2회 신규 등록, 같은 CA의 다른 장비 거절, 과거 핀 거절, 만료 체인 거절(OpenSSL verify code 10), 첫 CAS 커밋 직후 연결 종료·DB 재개 뒤 중복 감사 행 0건 통과. 암호화 키 재개·잘못된 암호 거절, 승인 CSR·잘못된 슬롯 거절, 리프 기간 상한과 경보 세 단계도 통과. 모든 키·SQLite DB는 시험 임시 디렉터리에서 생성 후 정리했다. python tools/check_fleet5_authority_replacement_r2.py는 원래 기대값 113개 통과, 기존 HOLD 인스턴스 recovery=NOT_STARTED. Docker·실제 PostgreSQL/노드·잔여 24시간 관측·운영 CA 발급은 미실행이다.

**시간 예산(추정)**: 사전 백업·원장 대조 30~60분, 오프라인 CA·CSR 준비 30~60분, 기존 3대와 CP 전환 45~90분, PC1·PC5 등록·초기 검증 30~60분. 합계 2시간 15분~4시간 30분에 연속 관측 24시간을 더한다. 어댑터 구현·독립 검토·승인 대기와 실패 복구 시간은 별도다. 라이브 절차의 실행 SLA는 미확인이다.

**소유자가 정할 사항**: (1) 루트 키를 암호화 USB와 오프라인 금고 중 어디에 보관할지, 창이원 외 복구 대리인과 발급 승인자는 누구인지, (2) 실제 점검 창과 중단 허용 시간, 경보를 받을 사람, (3) Claude 검토와 serving 어댑터 합격 후 어느 시점에 운영 실행을 허가할지. 5대 등록과 창이원의 복구 담당 지정은 이미 결정됐다.
