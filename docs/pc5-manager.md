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

최초 한 번만 로컬 엔진에 볼륨을 만든다.

```powershell
docker.exe --host=npipe:////./pipe/dockerDesktopLinuxEngine volume create --driver local sv-pc5-fixed
```

Linux VM 안의 /var/lib/docker/volumes/sv-pc5-fixed/_data를 같은 절대 경로로 연결한다. 다른 경로, 드라이버, 외부 저장소 옵션은 거절한다. 이 아래 config는 0:1000 0750, config/state와 그 안의 journal은 1000:1000 0700, worker와 etc는 0:0 0700이다. 관리 컨테이너에서 etc를 /etc/saintvision으로도 연결한다. 실제 노드는 config를 읽기 전용, config/state를 쓰기 가능한 bind로 연결한다. Windows 폴더를 상태 경로로 쓰지 않는다. 관리 컨테이너는 종료 후 삭제되고 볼륨은 남는다. Desktop 초기화, 볼륨 삭제 또는 별도 엔진 전환은 복귀 절차가 아니다.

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

4. 그 뒤 설치·마감은 기존 패키지 인자를 유지하여 `python tools/pc5_manager.py worker install` 또는 `worker finalize`를 사용한다. --worker-root는 위 VM 경로 아래 worker이며 자료 경로도 Linux 경로다. 둘째 이후에는 [정지 허가 중계](renewal-relay.md)를 사용한다. node5의 worker 계획은 이미지 안의 /opt/saintvision/worker/worker_leaf_rotation.py를 지정한다. PC3에서 발급한 범위와 설치 영수증 반영 및 verify가 별도로 필요하다.

## Docker 제어 권한

prepare와 import-node5는 소켓을 받지 않는다. 배치 측정·생성·시작·마감·재기동·상태 및 암호화 백업의 전후 신원 대조는 Docker inspect, exec, start, stop 등이 필요해서 소켓을 받는다. 이 권한은 데몬 전체에 영향을 줄 수 있다. 승인한 이미지와 고정 경로만 사용한다. 소켓 GID가 0이거나 동일 절대 경로의 bind, 볼륨 하위 경로 마운트, Linux 파일 소유권이 지원되지 않으면 중단한다. 실제 Desktop 설정은 현장에서 확인해야 한다.

첫 갱신 전에는 SaintVisionIssuance/backup-node5에 승인된 founding.json만 넣는다. 원문 승인 해시와 백업 담당의 독립 확인된 공개 수신자로 python tools/pc5_manager.py backup-setup --sha256 HEX --recipient AGE 를 실행한다. 복구용 개인 키는 받지 않는다.
