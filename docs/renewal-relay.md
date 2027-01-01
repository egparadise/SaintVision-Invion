# 둘째 정기 갱신부터 쓰는 정지 허가 중계

PC5에서 설치와 마감 때 각각 한 번 실행한다. BATCH는 승인한 batch.json 원문 SHA-256 소문자 64자리다. 첫 갱신은 이 정지 요청이 없으므로 기존 first-release 절차를 쓴다.

```
python tools/renewal_relay.py install BATCH
python tools/renewal_relay.py finalize BATCH
```

## 한 번 준비할 접속

PC5 사용자 소유의 보호된 NTFS SaintVisionIssuance/relay.json(사용자 홈 기준)에 기존 접속값만 등록한다. Linux 시험 진행자는 /etc/saintvision/relay.json을 쓴다. nodes에는 node1부터 node5까지 실제 nod_ 식별자를, hosts에는 node1부터 node4까지 아래 형태의 객체를 각각 둔다. PC5의 managerImage에는 [수동 기동 안내](pc5-manager.md)에 따라 관리 이미지 ID를 고정한다. PC5는 Ubuntu WSL을 사용하지 않는다. Linux 진행자는 관리 이미지가 지정되지 않은 경우 로컬에서 직접 실행한다. SSH 접속, 비대화식 sudo 권한 또는 고정 관리 이미지가 준비되지 않았으면 진행하지 않는다.

```json
{"host":"example.invalid","user":"operator","port":22,"alias":"fixed-node1","knownHosts":"ABSOLUTE_PIN_FILE","identity":"ABSOLUTE_EXISTING_IDENTITY"}
```

knownHosts는 같은 보호 영역에 이미 독립 확인한 alias ssh-ed25519 공개키 한 줄만 둔다. 접속 중 수집한 키를 등록하지 않는다. identity는 PC5의 기존 SSH 키 절대 경로다. 호스트 키가 다르거나 기존 로그인을 쓸 수 없으면 중단한다. 새 계정, 포트, 키 복사, 에이전트 전달이 필요 없다.

각 Linux 호스트에는 root 소유로 보호한 /opt/saintvision/renewal-endpoint 실행 파일을 설치한다. 기존 Python 환경과 이 버전 저장소를 고정하고 호출자의 환경을 들여오지 않는 래퍼 예시는 다음과 같다. PC3에는 기존 제어 서비스 의존성이 필요하다. SSH 로그인은 이 고정 명령을 sudo -n으로 실행할 수 있어야 한다.

```sh
#!/bin/sh
exec /usr/bin/env -i PATH=/usr/bin:/bin PYTHONPATH=/opt/saintvision/repo:/opt/saintvision/repo/services/control-plane/src /opt/saintvision/venv/bin/python /opt/saintvision/repo/tools/renewal_endpoint.py "$@"
```

## PC3에서 갱신 대상 확인

PC3의 고정 실행기에는 같은 판의 renewal_roster.py와 build_normal_renewal_pilot.py를 함께 설치한다. 기존 layout-state가 가리키는 운영 상태 폴더와 별도로, 정상 갱신 패키지를 풀어 검증한 root 소유 폴더의 절대 경로를 한 번 고정한다. NORMAL은 그 폴더다. 기존 값이 있으면 덮어쓰지 않고 중단한다.

```sh
sudo python3 -c 'import pathlib,sys,os; os.umask(0o077); p=pathlib.Path(sys.argv[1]).resolve(strict=True); (p/"tools/lan_pilot.py").stat(); pathlib.Path("/etc/saintvision/node-transition-approval/renewal-package").open("x").write(str(p)+"\n")' "$NORMAL"
```

PC3에 발급 중계로 받은 issuance/exchange/작업UUID의 request.json, approval.json, response.json과 기존 상태의 원본 요청을 마감까지 유지한다. 매 자리 직전 PC3는 쓰기 잠금 아래 운영 배치와 저널, 요청과 승인 서명, 발급 결과, DB의 이탈 마감과 활성 명단을 다시 확인한다. PC5는 고정 SSH로 받은 명단과 배치 해시 및 단계를 확인한다. 확인은 20초 정지 요청을 만들기 전에 끝난다.

relay.json의 다섯 자리 대응표를 유지한다. 승인 원문에서 제외된 자리에 마감된 정식 이탈 기록이 없으면 중단한다. PC5 노드가 빠져도 PC5에서 같은 두 명령을 실행하며 관리 컨테이너는 호출하지 않는다. PC3의 제어 역할은 계속 필요하다. 응답이 없는 활성 노드를 건너뛰지 않는다.

## 배치별 현장 준비와 순서

각 자리의 /etc/saintvision/renewal-relay/BATCH/install/node1/worker 등에서 자리, 단계, 배치를 실제 값으로 바꾼다. PC3에는 각 자리의 worker 대신 issue를 준비하며 node3은 두 폴더 모두 필요하다. root 소유 0700 폴더에 다음 두 파일을 0600으로 둔다.

* scope.json은 기존 provision_renewal_scope.py --apply --receipt의 공개 결과다. 두 쪽에 같은 원문을 쓴다.
* plan.json은 로컬에만 두는 객체다. 공통 node는 승인한 nod_ 식별자다. worker에는 worker(패키지의 worker_leaf_rotation.py), worker-root, bundle(해당 노드 폴더), renewal-batch(batch.json), 설치 시 fleet-check 또는 마감 시 commit-receipt의 절대 경로를 둔다. issue에는 tenant와 epoch UUID, dsn-file, control-key, control-cert, ca, node-cert(설치는 previous-node-cert.pem, 마감은 node-cert.pem), proposal(rotation.json)의 PC3 내부 경로를 둔다. 경로나 비밀 파일을 다른 PC로 보내지 않는다.

설치 전 각 노드의 기존 검사와 허가 준비를 마친다. PC5는 매 자리마다 PC3의 status와 필요한 hold를 먼저 실행한다. 노드는 원래 패키지로 실행하고 PC3는 기존 issue로 서명한다. PC5는 요청과 허가의 원문만 전달하며 TTL은 20초다. worker completed는 노드 명령 종료만 뜻한다. 해당 자리 worker/delivering에 기록된 하위 폴더의 receipt가 노드 표준 출력이다. 설치 때 기존 stage-leaf-rotation-batch로 설치 영수증을 반영하고 매번 기존 PC3 verify의 새 관측과 확인 절차를 수행한다. 별도 관측과 영수증은 이 중계로 전송하지 않는다. PC5는 15분을 기준으로 PC3 verified를 기다리며 마지막 5초 대기와 상태 조회(제한 130초)만큼 더 걸릴 수 있다. PC3에서 verified를 확인한 뒤에만 다음 자리로 간다. 승인된 모든 자리의 설치 확인 뒤에만 기존 commit을 진행하고 마감 중계를 실행한다. 마감 증명과 retire는 기존 순서를 유지한다.

오류가 나면 마지막 pending 자리에서 멈춘다. PC3 status와 노드 기록을 조사한다. 허가 전달 전 끊겼다면 미사용 허가 만료를 PC3에서 확인하고 출력된 같은 명령을 실행한다. 새 일회용 폴더와 nonce를 사용하며 이전 응답은 재사용하지 않는다. 전달 후 completed가 있으면 재실행 시 노드 명령을 반복하지 않는다. delivering만 있으면 정지가 일어났을 수 있으므로 해당 기록을 지우지 말고 기존 중단 복구와 독립 verify를 수행한다. 이미 verified인 자리는 PC3에서 재확인하고 건너뛴다. 대기 시간은 서명 기한을 늘리지 않는다.

## 첫 마감의 선택적 왕복

분리 서명 도구 node_first_release_signing.py와 같은 버전의 node_finalization_release.py가 두 PC에 설치된 경우만 쓴다. PC4에는 위 래퍼의 이름을 /opt/saintvision/first-release-endpoint로, Python 파일을 tools/first_release_relay.py로 바꿔 별도 설치한다. PC4 issue의 --sign-exchange는 root 소유 0700인 /etc/saintvision/first-release-exchange로 고정한다. 이 기능은 PC3의 정기 갱신 정지 허가와 별개다.

PC4 화면에 나온 requestSHA256을 HASH 자리에 직접 입력한다. 전송된 파일에서 계산한 값으로 대신하지 않는다.

```
python tools/first_release_relay.py HASH
```

PC5에서 화면에 표시된 별도 서명 명령을 다른 터미널에서 실행한다. 운영자가 내용을 확인하고 서명하면 중계가 같은 요청에 묶인 봉인 응답만 PC4로 돌려준다. 서명키나 암호를 중계에 입력하지 않는다. 전송 성공 뒤 PC4 issue의 최종 허가 결과를 확인한다. 전송이 끊겼다면 동일한 유효 요청에만 같은 명령을 반복한다. 이미 응답이 있다면 다시 서명하지 않는다. 5분 이내의 원래 기한이 지나거나 PC4 대기 작업이 끝났다면 새 issue부터 시작한다.

## 창설 뒤 정식 이탈

**영구 퇴역 명령을 실행하지 않는다.** 이 판의 창설 운영 계정은 영구 퇴역 이력이 있으면 남은 노드의 갱신을 진행할 수 없다. 기존 퇴역 이력이 있거나 장비 정지를 확인하지 못했으면 여기서 중단한다.

PC3에서 배정을 닫고 해당 장비의 물리 정지와 격리, 인증서 해지 및 직전 회차의 마감을 확인한다. STOPPED는 승인한 실제 노드 ID다. 설치 담당자는 보호된 임시 디렉터리에 root 소유 0600 일반 파일 LOGIN을 준비한다. 첫 줄은 기존 설치 계정명, 둘째 줄은 암호다. 접속 대상은 기존 창설 상태에서만 읽는다. 명령줄이나 환경, 셸 기록에 암호를 넣지 않는다. 이 명령은 설치 계정을 쓰므로 행 보안이 적용되지 않는다. 아래 세 명령에만 일시적으로 사용하고 작업을 마치거나 중단하면 임시 파일을 제거한다. 정지 확인은 현장 운영자가 책임진다.

~~~sh
python "$PILOT" --state "$STATE" authorize-renewal-departure --bundle "$BUNDLE" --departure "$COMMITS" --revocations "$REVOKED" --installation-login "$LOGIN" --stopped-node "$STOPPED" --inspect --requester "$PERSON" --automatic-cause "$CAUSE"
# 원문을 확인하고 기존 승인 절차를 마친 뒤 같은 폴더의 approval.json을 사용한다.
python "$PILOT" --state "$STATE" authorize-renewal-departure --bundle "$BUNDLE" --departure "$COMMITS" --revocations "$REVOKED" --installation-login "$LOGIN" --stopped-node "$STOPPED" --check
python "$PILOT" --state "$STATE" authorize-renewal-departure --bundle "$BUNDLE" --departure "$COMMITS" --revocations "$REVOKED" --installation-login "$LOGIN" --stopped-node "$STOPPED" --apply --confirm "$CONFIRM"
~~~

자동 격리 사유를 직접 확인한 경우에만 CAUSE를 제공한다. 수동 격리이면 해당 옵션을 생략한다. CONFIRM은 check에서 확인한 원문 해시다. 적용 중 끊기면 같은 원문과 해시를 유지해 다시 확인하고 적용한다. 이탈 마감이 확인된 뒤 다음 갱신은 원래 제한 접속과 각 장치의 정지 작업자만 사용한다.
