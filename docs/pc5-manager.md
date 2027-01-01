# Windows 작업 노드의 수동 복귀와 초기 반입

PC5와 Docker Desktop이 다시 시작되어도 노드는 자동으로 돌아오지 않는다. Docker Desktop에서 Linux 엔진이 준비된 뒤 PC5의 승인된 작업 폴더에서 다음 한 줄을 실행한다.

```powershell
python tools/pc5_manager.py start
```

상태만 확인하려면 `python tools/pc5_manager.py status`를 사용한다. 두 명령은 자동 복귀가 꺼져 있음을 표시한다. 기존 Linux 호스트의 systemd 감독과 별개다. Ubuntu WSL을 호출하거나 Docker의 restart=no를 바꾸지 않는다.

기동 전에 고정 SSH로 확인한 PC3의 시각과 Linux VM 시각이 5초 이내이고 조회와 재검사가 5초 안에 끝나야 한다. 서명된 호스트·배치·세대와 노드 ID, 인증서와 정책 기한, 저널, 퇴역·격리·일시 중지, 미완료 갱신과 기존 감독 상태도 확인한다. 창설한 노드는 서명된 창설 기동 기록과 완료 기록이 필요하다. 교체한 노드는 이전 컨테이너가 정지돼 있어야 한다. 동일 ID의 exited 상태에서만 시작하고 직후 다시 검사한다. 이미 실행 중이면 재시작하지 않는다. 검사 실패 또는 결과 불명은 직접 조사한다. 승인 기한이 지났거나 컨테이너가 사라진 경우 새 승인이 필요하다.

## 이미지와 저장 위치

승인된 합본의 tools와 패키지를 함께 사용한다. 배치와 첫 기동, 백업 기능을 각각 제공하는 node_layout_endpoint, node_first_launch, node_founding_backup이 포함된 합본이어야 한다. 빌드 작업자가 승인된 소스에서 다음과 같이 준비한다. PACKAGE는 추출한 정기 갱신 패키지 경로다. 해당 디렉터리 자체에 deploy/lan이 있어야 한다.

```sh
python tools/package_normal_renewal.py --repository . --output renewal.tar
mkdir PACKAGE
tar -xf renewal.tar -C PACKAGE
docker buildx build --load --build-context renewal=PACKAGE -f deploy/Dockerfile.pc5-manager -t sv-pc5-manager:local .
docker image inspect sv-pc5-manager:local --format '{{.Id}}'
```

PC5에 승인한 이미지를 적재하고 독립적으로 확인한 sha256: 이미지 ID를 [고정 중계 설정](renewal-relay.md)의 managerImage에 넣는다. generation은 승인한 양의 정수다. previous에는 창설 시 JSON null을 명시하고 교체 시 이전 컨테이너 ID 64자리를 넣는다. 필드 누락이나 문자열 null은 허용되지 않는다. PC5의 Docker CLI는 Program Files 아래 Docker Desktop 프로그램과 로컬 Linux 엔진 전용 파이프를 사용한다. 관리 이미지는 실행할 때 자동으로 내려받지 않는다.

## 창설 전 필수 보존 시험

Docker Desktop 자동 업데이트를 끄고 창설부터 24시간 관측 완료까지 유지한다. [Docker Engine 26.0](https://docs.docker.com/engine/release-notes/26.0/) 이상과 CLI 26.0 이상, API 1.45 이상이 필요하다. 시험은 승인한 관리·노드 이미지와 무작위 이름의 일회용 볼륨을 쓴다.

1. 정지된 컨테이너는 재시작 정책이 no 또는 미지정이어야 한다. 정지된 always가 있으면 중단하고 소유자와 별도로 결정한다. 실행 중인 컨테이너는 always이며 재시작 동안 잠시 중단해도 되는 경우에만 허용한다. 노드 이름, 볼륨, 승인 외부 포트나 Docker 소켓과 겹치면 중단한다. 기존 컨테이너 설정과 볼륨은 변경하지 않는다. Desktop 설정에서 업데이트 확인과 자동 다운로드, 구성 요소 자동 업데이트를 모두 끈다. 도구는 Windows의 [설정 파일](https://docs.docker.com/desktop/settings-and-maintenance/settings/)을 재시작 전후에 읽는다. 값이 없거나 관리 정책 파일이 있으면 중단한다.
2. Orca 밖의 Windows PowerShell에서 승인된 저장소 폴더로 이동하고 아래 한 줄을 실행한다. 승인한 관리 이미지 ID와 노드 이미지 ID 및 node5가 사용할 외부 포트를 각각 `$manager`, `$nodeImage`, `$port`에 넣는다.

```powershell
python -B tools/pc5_volume_check.py ready --image $manager --node-image $nodeImage --port $port
```

3. 먼저 모든 사용자 작업을 저장하고 기존 서비스에 대한 쓰기를 마친다. 화면에 나온 기존 컨테이너의 이름과 상태를 확인하고 실행 중인 항목의 일시 중단에 동의할 때만 `RESTART`를 입력한다. 종료 안내가 나오면 사용자가 직접 Desktop을 완전히 종료한다. 시작 안내가 나온 뒤에만 직접 다시 켠다. 도구가 Desktop을 조작하지 않는다. 각 단계에서 최대 5분 기다린다.
4. 기존 컨테이너가 복귀하면 자동으로 일회용 노드를 기동한다. `PC5_NODE_PROBE_OK` 옆에 소요 초가 나오고 마지막 한 줄이 `PC5_READY_OK`로 시작해야 한다. 기존 서비스가 있었다면 각 서비스의 상태 검사와 실제 사용 확인도 통과해야 S3로 간다. 실행 상태만으로 서비스 정상 복구나 기존 데이터 보존을 확인할 수 없다. 종료와 복귀 관측 시각은 UTC다. 버전과 소켓 그룹, UID 1000의 소켓 접근, 시험용 컨테이너의 재기동 여부, 볼륨과 표식의 소유자·권한·읽기 전용 연결·내용 해시를 대조한다. 소켓은 그룹 조회와 고정된 GET /_ping 검사에서만 연결한다. 읽기 전용 마운트도 데몬 제어 권한이 있으므로 승인된 관리 이미지로만 검사한다.
5. 성공하면 방금 만든 시험 컨테이너와 볼륨만 제거한다. 중단되면 남은 시험 자료를 임의로 삭제하지 말고 보고한다. 기존 before와 after 결과만으로 창설하지 않는다. 실제 업데이트 전후에도 각각 다시 확인한다.

### 일회용 노드가 확인하는 범위

승인된 관리 이미지에서 합성 자료를 생성하고 실제 import-node5와 trust-operator로 반입한다. 노드의 전용 bridge에서 IP 마스커레이드와 컨테이너 간 통신을 끄고 임시 루프백 포트 하나만 게시한다. 호스트로 통하는 경로는 남으므로 운영망의 완전한 격리를 증명하지 않는다. 실제 제어 서버나 운영용 키, 운영용 볼륨과 데몬 소켓을 이 노드에 연결하지 않는다. 기동, 명시적 정지 후 재기동, 합성 CA·인증서·정책 교체 뒤 기동 때마다 새 연결로 양쪽 인증과 응답 시각을 확인한다. 종료할 때 시험용 컨테이너·네트워크·볼륨을 정리하고 기존 컨테이너와 운영 볼륨의 상태를 다시 확인한다.

이 확인은 고정된 운영 배치의 서명과 서버 장부, 실제 갱신 허가의 발급·소비·마감을 포함하지 않는다. 해당 절차는 별도 갱신 시험에서 확인한다.

[Docker 관리 볼륨](https://docs.docker.com/engine/storage/volumes/)은 컨테이너와 독립적으로 유지된다. 임의의 VM 폴더는 쓰지 않는다. 현장 시험을 통과하고 최초 창설할 때만 로컬 엔진에 다음 볼륨을 만든다. 누락 시 복구 목적으로 다시 만들지 않는다.

```powershell
docker.exe --host=npipe:////./pipe/dockerDesktopLinuxEngine volume create --driver local sv-pc5-fixed
```

Linux VM 안의 /var/lib/docker/volumes/sv-pc5-fixed/_data를 같은 절대 경로로 연결한다. 다른 경로, 드라이버, 외부 저장소 옵션은 거절한다. 이 아래 config는 0:1000 0750, config/state와 그 안의 journal은 1000:1000 0700, worker와 etc는 0:0 0700이다. 관리 컨테이너에서 etc를 /etc/saintvision으로도 연결한다. 실제 PC5 노드는 같은 볼륨의 config를 /config에 읽기 전용으로, config/state를 /state에 쓰기 가능하게 volume-subpath와 volume-nocopy로 연결한다. Windows 폴더를 상태 경로로 쓰지 않는다. 관리 컨테이너는 종료 후 삭제되고 볼륨은 남는다. Desktop 초기화, 볼륨 삭제 또는 별도 엔진 전환은 복귀 절차가 아니다.

## 최초 창설 순서

1. PC5 사용자 홈의 보호된 SaintVisionIssuance 아래 node5 전용 NTFS 폴더에 아래 파일만 둔다. 인증서와 정책은 같은 승인 작업의 node5 자료여야 한다. 외부 확인값은 전송된 파일에서 다시 계산해 대신하지 않는다.

| 파일 | 출처 |
|---|---|
| node-key.pem | PC5에서 founding_prepare.py node --slot node5가 만든 이 노드의 키 |
| founding.json | 독립 승인된 창설 원문 |
| ca.pem | 같은 창설 작업 material의 공개 체인 |
| node-cert.pem, peer-policy.json | material/node5 폴더 |
| signer.pub | PC3 server 결과의 공개키 원시 32바이트 |
| limits.json | 사용 시에만 승인 원문과 별도 SHA-256 필요 |

2. 승인된 이미지 ID와 실행 프로필을 대조한 후 PC5에서 다음을 실행한다. FOUNDING_SHA는 승인 원문 SHA-256, NODE_IMAGE와 CPU_IMAGE는 각각 sha256: 이미지 ID, PROFILE과 EXECUTABLE은 승인된 실행 인자다. limits.json을 쓸 때만 `--limits-sha256 LIMITS_SHA`를 덧붙인다. import-node5가 디렉터리 준비도 수행한다.

```powershell
python tools/pc5_manager.py import-node5 --sha256 FOUNDING_SHA --image NODE_IMAGE --cpu-image CPU_IMAGE --profile PROFILE --executable EXECUTABLE
python tools/pc5_manager.py create-founding
```

반입 컨테이너는 지정된 node5 폴더만 읽기 전용으로 보며 네트워크, Docker 소켓, 추가 권한을 받지 않는다. 파일 소유권과 모드 설정·확인에 필요한 Docker 기본 권한만 남긴다. 입력 목록, CSR에 대응하는 키와 인증서, 발급 체인, 노드 신원, 승인 해시를 대조한다. 키 내용은 명령 인자나 환경변수로 보내지 않는다. Linux 사본은 UID 1000, 0400으로 저장한다. **Windows 원본은 SaintVisionIssuance/node5/node-key.pem에 남는다.** Windows 측 검사는 사용자 소유, 관리자와 SYSTEM 이외의 타인 접근 금지, 고정 NTFS, 링크·재분석 지점 금지를 요구한다. 기존 생성 폴더에서 복사한 경우 거기에도 원본이 남으므로 보호 상태를 유지한다. 자동 삭제하지 않는다.

파일을 다시 읽어 소유자와 권한, 내용이 모두 일치할 때만 신뢰 폴더에 create-founding.json을 마지막으로 게시한다. 중단 시 같은 입력으로 다시 실행한다. 기존 파일이 다르거나 이미 저널이 사용 중이면 중단한다. 생성 명령은 빈 worker가 필요하고 created에서 끝난다. 기존 노드 교체용 create와 initial을 창설에 쓰지 않는다.

3. 다섯 자리의 생성이 끝나면 보호된 SaintVisionIssuance/operator-node5에 기존 operator.pub 한 개만 둔다. 키 생성 때 따로 기록한 SPKI SHA-256을 사용해 `python tools/pc5_manager.py trust-operator --pin HEX`를 실행한다. 그 자리에서 공개키를 해시한 값을 입력하지 않는다. 기존 키나 핀이 다르면 교체하지 않는다. PC3 창설 상태 확인을 준비한다. PC5에서 배치 담당의 최초 기동 명령을 실행한다.

```powershell
python tools/node_layout_fleet.py --first --founding FILE --sha256 FOUNDING_SHA --image NODE_IMAGE --expires UTC_Z
```

## 갱신 자료와 결과

BATCH는 승인한 batch.json 원문 SHA-256이다. 매번 새 SaintVisionIssuance/renewal-node5/BATCH 아래 다음 폴더들을 준비한다. 다음 명령은 PC5에서 해당 자료가 도착할 때마다 한 단계씩 실행한다.

| 폴더 | 정확한 입력 | 명령 |
|---|---|---|
| inspect-install | batch.json, rotation.json, ca.pem, node-cert.pem, control-cert.pem, previous-node-cert.pem, peer-policy-overlap.json, peer-policy-final.json, previous-peer-policy.json, peer-floor-observation.json | `python tools/pc5_manager.py renew inspect-install BATCH --nonce HEX` |
| install | PC3의 fleet-check.json | `python tools/pc5_manager.py renew install BATCH` |
| finalize | commit-receipt.json, 첫 회만 first-release.json과 first-release.sig | `python tools/pc5_manager.py renew finalize BATCH` |
| 추가 입력 없음 | 마감 완료 뒤 | `python tools/pc5_manager.py renew attest-finalized BATCH` |

검사 결과 results/inspect-install-HEX.json을 PC3에 전달해 설치 허가를 받고, results/install.json을 PC3에 반영한 뒤에만 마감한다. 첫 회에는 마감 전 PC4 승인과 PC5 서명을 마친다. results/finalize.json과 results/attest-finalized.json도 같은 회차 아래에 있다. 설치 허가 60초와 첫 마감 허가 최대 5분은 발급 시각 기준이다. 만료되면 재발급하고 같은 단계 폴더의 허가 자료를 교체해 다시 실행한다.

첫 마감이 완료됐지만 결과를 저장하기 전에 PC5가 끊기면 같은 회차에서 `python tools/pc5_manager.py renew export-finalize BATCH`를 실행한다. 완료 표시와 허가 소비 기록, 원문과 보관 해시, 현재 마감 장부가 모두 같을 때만 결과를 복구한다. 마감이나 정지를 반복하지 않는다.

둘째 회부터는 install과 finalize 각각에 해당 PC3의 scope.json도 둔다. 이때 두 명령은 자료를 준비하고 멈춘다. 각 단계에서 [정지 허가 중계](renewal-relay.md)를 실행하고, 중계 중 PC3에 영수증을 반영할 때 `python tools/pc5_manager.py renew export-install BATCH` 또는 `python tools/pc5_manager.py renew export-finalize BATCH`로 해당 공개 결과만 가져온다. 전달 중단 기록이 남았으면 먼저 상태를 조사한다.

## Docker 제어 권한

prepare, import-node5, trust-operator, backup-setup, 갱신 반입 및 중계 결과 반출은 소켓을 받지 않는다. 배치 측정·생성·시작·마감·재기동·상태 및 암호화 백업의 전후 신원 대조는 Docker inspect, exec, start, stop 등이 필요해서 소켓을 받는다. 이 권한은 데몬 전체에 영향을 줄 수 있다. 승인한 이미지와 고정 경로만 사용한다. 소켓 GID가 0이거나 볼륨 하위 경로 마운트, Linux 파일 소유권이 지원되지 않으면 중단한다. 실제 Desktop 설정은 현장에서 확인해야 한다.

첫 갱신 전에는 SaintVisionIssuance/backup-node5에 승인된 founding.json만 넣는다. 원문 승인 해시와 백업 담당의 독립 확인된 공개 수신자로 python tools/pc5_manager.py backup-setup --sha256 HEX --recipient AGE 를 실행한다. 복구용 개인 키는 받지 않는다.
