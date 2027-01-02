# 다섯 노드의 창설 자료 준비

기준 8c139864. 각 명령은 승인된 배포본에서 실행한다. 실행 중 다음 명령에 표시되는 꺾쇠는 실제 경로와 검토값으로 바꾼다. 오류가 나면 다음 단계로 넘어가지 않는다. 같은 개인 키를 다시 만들거나 다른 PC에서 가져오지 않는다.

## PC와 파일

- PC3 서버, DB와 증거는 Linux에서 관리한다. PC2는 Linux 발급 전용이고 PC5는 Windows 서명과 대조를 맡는다. 다섯 PC의 노드 키는 각각 그 PC에서 만든다.
- Linux는 절대 경로, root 소유, 그룹과 타인 쓰기 금지인 경로를 쓴다. Windows 노드는 기존 PC5 보호 검사에 맞는 사용자 프로필 아래 SaintVisionIssuance 전용 NTFS 영역에 실행 파일과 출력 상위 폴더를 둔다. Windows에서는 PC5 전용 상위 폴더의 권한을 상속하고 새 폴더를 다시 검사한다. 상속이 꺼져 있거나 다른 사용자에게 권한이 열리는 경로에서는 키 생성 전에 중단한다. Windows 노드도 실행 파일은 실제 배포할 것과 동일해야 한다. 개인 키 폴더는 공유하거나 동기화하지 않는다.
- 다섯 노드의 기록 폴더는 모두 `O_TMPFILE`과 `/proc/self/fd`를 통한 파일 연결을 지원하는 Linux 파일 시스템이나 Docker 로컬 볼륨에 둔다. Windows 드라이브를 연결한 폴더에는 두지 않는다. 지원하지 않으면 노드가 첫 기동에서 거절된다. 첫 기동 전에 같은 파일 시스템의 별도 빈 폴더나 시험 볼륨으로 다섯 자리를 모두 확인하고, 실제 기록 폴더로 시험하지 않는다. 창설 백업의 확인 기록(`backup.json`, `backup.sig`)을 쓰는 백업 폴더와 확인한 해시를 쓰는 `T/first-release-inventories`도 같은 두 가지를 지원해야 하며, 백업 전에 같은 방법으로 확인한다.
- 아래의 P는 PC3에서 조립하는 공개 파일 폴더, E는 PC3 내부 증거 폴더, D는 PC3의 보호된 admin.dsn, T는 기존 node-transition-approval 신뢰 폴더다. 모든 --out은 새 폴더다. 승인·발급 도구가 쓰는 T는 도구에 고정되어 있다. 시스템 식별자 조회 권한과 기존 운영 DB 역할이 필요하다. 명령이 실패한 뒤 이미 만든 파일은 조사할 때까지 보존한다.
- 기존 prepare-worker.sh는 manifest.json, 정책, 인증서와 배포 묶음을 요구하고 기존 키를 재사용하므로 새 창설에는 먼저 실행하지 않는다. restore는 별도 임시 DB에서 복원 시험을 수행한다. 이 도구는 발급, 운영 서비스 시작, 운영 DB 변경, 정지 증명, 승인 소비를 하지 않는다.

## 최초 준비

1. PC3에서 서버 상태 폴더와 공개 요청을 만든다. 이후 같은 폴더에 관리자가 보호된 admin.dsn을 설치한다. 서버와 노드는 같은 PC에서도 서로 다른 폴더에 둔다.

~~~text
python tools/founding_prepare.py server --ip <ip> --executable <binary> --out <state>
~~~

2. 각 노드에서 해당 한 자리만 실행한다. 주소는 로컬 바인딩으로 확인한다. 승인된 외부 포트를 확인해 --port로 지정한다. node1~5를 각각 PC1~5에 대응시킨다. PC2와 PC5는 기존 안내서로 로컬 키를 먼저 만든다. PC1과 PC4는 첫째 줄, PC2·3·5는 둘째 줄만 실행한다. --local은 각각 PC2 발급 키 상위 폴더, PC3 서버의 public, PC5 보호 영역의 issuance 폴더다. --layout에는 배포 대상의 실제 컨테이너 명령을 docker inspect --format '{{json .Config.Cmd}}'로 추출한 UTF-8 파일을 쓴다. 기록이 없거나 경로가 맞지 않으면 중단한다.

~~~text
python tools/founding_prepare.py node --slot <slot> --ip <ip> --port <port> --layout <argv> --executable <binary> --out <node>
python tools/founding_prepare.py node --slot <slot> --ip <ip> --port <port> --layout <argv> --executable <binary> --local <local> --out <node>
~~~

PC3의 control-key.pem, signer-key.pem 및 노드별 node-key.pem은 계속 제자리에 둔다. P에는 각 노드의 public 하위 파일만 모은다. PC3 노드 묶음은 서버 공개 자료도 포함한다. 각 화면에 표시된 Review nodeN의 SHA-256 한 개씩을 공개 파일과 다른 경로로 전달한다. PC3에서 installation이 요구할 때 다섯 값을 순서대로 직접 입력한다. 첫 수집 때 틀린 값이 있으면 계획을 내지 않는다. 설치 담당은 승인된 실행 파일을 PC3의 T/executables/cp와 T/executables/node1부터 node5까지에 놓고 로그인 CA 공개 묶음을 T/login-ca.pem에 둔다. 실행 파일 해시는 조립 때 다시 대조한다.

3. PC3에서 실제 탐색 기록을 읽고 원본 원장을 찾지 못했음이 확실할 때만 검토한 보고서의 SHA-256을 지정한다. 조사 누락, 원장 발견, 복원 PC 부재 또는 결과 부재 시 중단한다. 도구는 보고서 내용에 대한 사람의 결론을 대신 내리지 않는다.

~~~text
python tools/founding_prepare.py restore --backup <backup> --out <witness>
python tools/founding_prepare.py evidence --search <search> --confirm-not-found <reviewed> --legacy <originals> --restore <witness> --out E
~~~

기존 rehearse_lan_upgrade.py가 보존한 manifest.json과 snapshot.dump, rehearse_independent_restore.py가 남긴 성공 결과가 필요하다. 아카이브와 결과의 SHA-256, 크기, 시간, 행 보존, 재실행, 권한, 격리 클러스터 제거를 대조한다. restore는 기존 복원 도구를 실행한다. 기본 postgres:16 이미지를 로컬에 준비한다. 성공한 실행만 별도 보호 폴더에 result.json과 witness.json을 남긴다. manifest·덤프·결과 파일의 원문 해시를 고정하고 evidence와 설치 계획 생성, 이후 계획·조립에서 원본을 다시 읽는다. 해당 폴더와 원본 백업을 이동하지 않는다. --legacy에는 원래 배포에서 조사한 ca.pem, signer.pub, devices.pem이 있는 보호 폴더를 지정한다. P의 복사본과 다른 원본 경로여야 한다. 결과의 운영 인수·외부 보관·시점 복원 여부는 바꾸지 않는다. E의 search.md, search.json, backup.json, restore.json, provenance.json과 원본 백업은 PC3 안에서만 보존한다.

4. P에 PC2가 만든 root.pub, issuer.pub와 PC5의 bootstrap.pub 및 각 이름의 .spki-sha256을 독립 확인해 놓는다. 기존 CA 공개 묶음 원본 old-chain.pem, 기존 서버와 노드 이력의 모든 공개 인증서를 이은 old-devices.pem, 기존 실행 서명 공개키 원본 32바이트 old-signer.pub도 필요하다. 발급 당시 공개 자료를 확인할 수 없으면 멈춘다. 장치 인증서와 DB에 남은 채널·감사 지문을 대조한다. E/sources.json은 원본 경로를 기록하는 PC3 전용 자료다. 설치 서명은 inventory.json을 통해 기존 세 원본의 지문과 다섯 묶음의 확인값, 실제 배치 조사값을 고정한다.

~~~text
python tools/founding_prepare.py installation --public P --dsn-file D --evidence E --out <installation>
~~~

PC3 DB 시계에서 24시간 뒤로 보수적으로 만료를 정하고 루트와 발급 CA 각 한 번, 같은 CP 공개키 최대 세 번을 예약한다. inventory.json과 installation.json을 대조한다. PC5의 기존 sign_issuance.py installation으로 서명하고 세 PC의 설치 원장에 installation.json, installation.sha256, installation.sig, bootstrap.spki-sha256을 설치한다. 공개키와 독립 지문 설치 및 PC2 루트·발급 CA 발급은 기존 안내서를 따른다. P에 PC2의 chain.pem을 추가한다.

## 임시 발급과 본 발급

임시 CP 발급 직전마다 PC2에서 원장을 잠그고 검증해 공개 이력을 내보낸다. history.json만 PC3 P로 옮긴다. PC3에서 임시 계획을 만든다.

~~~text
python tools/founding_prepare.py history --installation <installed> --out <history>
python tools/founding_prepare.py plan --temporary --public P --dsn-file D --evidence E --requester <requester> --out <temporary>
~~~

PC5에서 기존 sign_issuance.py control로 서명하고 PC2에서 기존 prepare_leaf.py로 CP만 발급한다. 임시와 본 계획은 매번 새 작업 번호와 plan.json, legacy.json, use01b.json을 생성한다. 세 파일과 서명 plan-signatures.json은 해당 작업 번호의 T/founding 하위에 설치한다. 임시 발급 이력은 PC2가 다시 대조한다. 01b 뒤 PC2의 봉인 결과 closure.json을 PC3 설치 원장에 전달하고 기존 폐쇄 등록과 한 사람 방식 활성화를 완료한다.

### 본 계획 전에 PC3의 접속 계정 바꾸기

설치 계획과 임시 계획에는 이전 DB의 조회 계정을 쓴다. 서버를 멈춘 상태에서 별도 설치 관리자가 창설 표 설치를 마치고 [운영 계정 설정과 대조](../deploy/lan/transition/SUCCESSION.md)를 완료하면, 그 관리자가 PC3에서 D를 승인된 창설 원장 운영 계정의 접속 파일로 교체한다. 이미 같은 계정을 쓰고 있다면 실제 로그인과 대조 결과를 확인한다. 대상 DB·조직·복구 세대가 이전과 같아야 한다. 접속이 안 되거나 대조가 다르면 본 계획을 만들지 않는다.

D는 같은 상태 폴더의 root 전용 일반 파일로 유지한다. 접속 문자열을 화면이나 명령 기록에 남기지 않는다. 봉인 등록과 승인 방식 설정, 백업에는 각 절차의 전용 접속을 쓰고 D에 저장하지 않는다. 설치 계획과 임시 계획은 D의 내용을 포함하지 않는다. 창설 때는 D에서 읽은 접속 정보가 비공개 상태에 기록되므로 본 계획부터 마감까지 D를 바꾸지 않는다.

~~~text
python tools/founding_prepare.py plan --public P --dsn-file D --evidence E --requester <requester> --out <full>
~~~

계획 만료는 DB 시각부터 4시간이고 임시 계획은 설치 만료를 넘지 않는다. 본 계획은 71시간 뒤 리프 만료와 4시간 겹침을 제안하고 기존 첫 갱신 시간 검사를 적용한다. PC3의 제품 등록·승인·영수증과 PC5 전달 서명을 받은 뒤 PC2에서 CP와 node1부터 node5까지 발급한다. P에 본 계획 세 파일과 plan-signatures.json, 작업번호-CP.pem과 작업번호-nodeN.pem을 모은다. 계획별 폴더를 구분하며 이전 원문을 덮어쓰지 않는다.

## PC3 원문 조립

~~~text
python tools/founding_prepare.py assemble --public P --dsn-file D --evidence E --out <assembled>
~~~

차단 승인, 이전 등록, 발급 계획·영수증과 DB 사용 이력, 실행 파일, CA와 인증서, 노드별 정책을 검사한다. T/founding/작업번호 아래에 증거와 material을 배치한다. 같은 경로의 다른 내용은 거절한다. 배포 프로필은 기존 분리형 /config 인증서와 /state/peer-policy.json이다. 해당 배치가 아닌 현장은 진행하지 않는다. 기존 read_approval을 통과해야 founding.json이 나온다. PC3에서 이 원문을 별도 제품 승인한 뒤 정지·잠금·begin 절차를 따른다. 준비 명령의 성공은 실제 begin이나 운영 인수가 아니다.

switched 단계에서 승계할 때만 본 plan과 assemble 양쪽에 --previous <직전 founding.json>을 추가한다. 원래의 공개 조사값, 키, 주소, CSR, 증거를 유지한다. 현재 DB 원문과 단계, 다섯 채널의 버전, 퇴역 등록을 대조하고 새 작업으로 여섯 장을 다시 발급한다. 준비 중인 다른 단계의 승계는 지원하지 않는다.
