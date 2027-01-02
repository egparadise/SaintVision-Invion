# 내부 TLS로 파일 업로드 켜기

먼저 [서버 이미지 확인과 복귀 절차](../../release/README.md)에 따라 current.env와 previous.env에 동일한 `INV_MINIO_IMAGE`를 지정한다. 감사용 mc 이미지를 별도 적재한 뒤 각 구성으로 `bash deploy/release/pc3-services.sh preflight`를 실행한다. 현재 서버와 이미지 ID가 다르거나 감사 클라이언트가 없으면 전환을 중단한다.

기존 Linux 제어 서버와 같은 호스트에 MinIO가 있는 환경용이다. [업로드 준비와 정리](../user-file-uploads.md)를 함께 적용한다. 기존 저장소와 데이터 볼륨은 유지한다. 기존 HTTP 접속을 다른 주소로 확장하지 않는다.

1. 운영자는 기존 Compose 프로젝트와 네트워크, 승인된 MinIO 이미지, API와 worker가 읽는 설정 볼륨, 버킷·prefix·providerId·리전, 복구 epoch를 대조한다. 네트워크에서 minio 이름이 승인된 인스턴스 하나만 가리키고 외부에 공개되지 않았는지 확인한다. 전용 쓰기 계정과 정책은 tools/attest_part_writer.py로 검사한다. 제품 버킷은 버전 관리를 한 번도 켠 적이 없어야 한다. 별도 PITR 버킷은 버전 관리를 유지한다. 기존 설정과 볼륨 참조를 보호된 장소에 보존한다.
2. 내부 CA로 DNS SAN storage.sv.internal인 서버 인증서를 발급한다. 호스트의 root 전용 INV_UPLOAD_TLS_DIR에 fullchain.pem과 key.pem을 설치한다. 개인 키는 0600, 디렉터리는 0700이다. root 소유이고 쓰기 제한된 공개 CA 파일을 별도의 INV_UPLOAD_CA 절대 경로에 둔다. API나 정리 작업에 서버 개인 키 또는 관리자 자격을 주지 않는다.
3. 기존 내부망 이름을 INV_UPLOAD_NETWORK에 지정한다. INV_UPLOAD_PROXY_IMAGE는 승인한 nginx 다이제스트로 고정한다. 실행 52810438796에서 사용한 값은 nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce다. 호스트 루프백 9444 포트가 비어 있고 네트워크 별칭이 중복되지 않아야 한다. 별도 프로젝트에서 다음을 실행한다.

```sh
docker compose -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml config --quiet &&
docker compose -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml up -d
```

4. 관문은 호스트 루프백과 지정한 사설 브리지에서만 TLS를 받는다. 기존 minio:9000까지의 마지막 구간은 같은 호스트의 격리된 브리지 안에서 HTTP다. 따라서 그 브리지에 신뢰할 수 없는 서비스나 다른 호스트가 있으면 설치를 중지한다. 기존 외부 포트나 방화벽을 추가하지 않는다. 저장소 컨테이너 교체로 내부 IP가 바뀌면 관문을 다시 기동하여 확인한다.
5. 기존 쓰기를 비우고 새 설정 볼륨을 만든다. API와 worker의 configurationReadiness.objectStore.endpoint, 정리 작업의 동일 설정, 관리자 작업의 INV_OBJECT_STORE_ENDPOINT를 모두 https://storage.sv.internal:9444 로 맞춘다. API와 worker 및 정리 프로세스에는 기존 신뢰 루트와 위 공개 CA를 담은 번들을 읽기 전용으로 연결하고 SSL_CERT_FILE로 지정한다. 프록시를 쓰는 환경에서는 이 이름을 NO_PROXY에 포함한다. 관리자 도구는 일회용 mc에 별칭을 루프백으로 지정하고 CA만 마운트한다. Docker 소켓과 개인 키를 넘기지 않는다. 검사 주체는 호스트의 기존 Docker 관리자다.
6. API와 정리 작업에 INV_PART_WRITER_PROOF의 **상위 디렉터리**를 동일 위치로 읽기 전용 마운트한다. 파일 한 개만 마운트하면 원자 교체가 보이지 않는다. 먼저 두 정기 작업을 가동한다. 관리자 비밀은 보호된 입력에서만 주입한다. 명령행·로그·공유 문서에 남기지 않는다. userUploads를 true로 바꾼 설정으로 승인된 전환 절차를 따라 적용한다. 한도 조회, 실제 업로드 후 재다운로드 및 해시 일치, 알림 수신을 확인한다. /readyz만으로 판단하지 않는다.
7. 멈추는 방법은 두 가지이고, 다시 여는 확인은 따로 한다.
   - **새 업로드만 막을 때**는 `systemctl stop sv-upload-writer.timer`를 쓴다. 마지막 쓰기 증거가 60초를 넘기면 새 업로드의 시작과 한도 조회가 503으로 닫힌다. 이미 올린 파일의 목록과 내려받기는 계속된다. 그 전에 시작한 업로드는 남은 조각을 보내고 끝낼 수 있다. 정리 타이머와 관문은 그대로 둔다. 다만 정리 작업도 같은 증거를 요구하므로 증거가 만료된 동안에는 정리가 실패하고 실패 알림이 계속 온다. 이때는 기한이 지난 업로드와 남은 조각이 치워지지 않고, 중간에 끊긴 검증도 이어지지 않는다.
   - **다시 열 때**는 `systemctl start sv-upload-writer.timer`를 쓴다. 이것만으로 바로 열리지는 않는다. 새 업로드의 시작과 한도 조회는 60초 미만의 쓰기 증거와 3분 이내의 정리 성공 기록을 모두 요구한다. 새 쓰기 증거가 생겼는지 보고, 그 뒤의 정리 작업이 `errors` 0으로 끝났는지 기록에서 확인한다. 치울 것이 남아 있으면 `errors`가 0이어도 정리 서비스의 종료 코드는 1일 수 있다. 마지막으로 한도 조회가 성공해야 다시 열린 것이다.
   - **`userUploads`를 false로 되돌리는 것**은 저장소를 처음 상태로 되돌릴 때만 쓴다. 이 동안에는 새 업로드뿐 아니라 이미 올린 파일의 목록과 내려받기도 503으로 막힌다. 파일은 저장소에 그대로 남고, true인 설정으로 다시 켜면 읽힌다. 먼저 쓰기 증거 타이머를 멈춘다. 멈춘 직후에는 아직 새 업로드가 시작될 수 있으므로, 마지막 증거가 60초를 넘겨 한도 조회가 503이 된 것을 본 뒤에 진행 중인 업로드(기한이 남은 `uploading`, `verifying`)가 0건인지 확인한다. `verifying`이 줄지 않으면 끄지 말고 타이머를 다시 켜 정리 작업이 이어서 끝내게 한다.
   TLS까지 되돌릴 때도 같은 순서로 새 시작이 닫힌 뒤 쓰기와 전송을 모두 비우고 이전 설정·신뢰 번들·볼륨으로 API와 worker를 함께 복원한다. 이전 주소에서 기존 체크포인트를 읽는지 확인한 뒤에만 위 전용 프로젝트에서 stop upload-tls를 실행한다. 이전 설정의 userUploads가 false이면 올린 파일은 이때 읽을 수 없으므로 확인 대상이 아니다. 볼륨과 증거 원장은 삭제하지 않는다.

GitHub 52810438796은 격리된 테스트용 인증서로 정상 경로와 동일 CA의 다른 DNS SAN 거절을 확인했다. 실제 장비 인수와 구분한다.

## PC3 전환과 복귀 명령

설치 전에 Docker Engine 28 이상과 다른 PC에서 9444와 9000에 접속할 수 없음을 확인한다. 저장소 주소가 바뀌면 기존 체크포인트와 파일 읽기도 관문을 사용한다. 관문 중단이나 인증서 만료는 이들까지 중단시킨다. 관문 단일 요청 상한은 64 MiB다. 포털의 사용자 조각 한도는 16 MiB로 유지한다. 격리 실행 52812468974에서 16 MiB + 1바이트와 정확히 64 MiB의 스냅샷 확정과 재조회, 잘못된 인증서 거절을 확인했다.

저장소 루트에서 전용 관리자 셸을 쓴다. /etc/saintvision/upload 아래에 root 전용 0600 파일을 보존한다. tls.env에는 INV_UPLOAD_PROXY_IMAGE, INV_UPLOAD_TLS_DIR, INV_UPLOAD_NETWORK, INV_UPLOAD_CA를 둔다. current.env와 previous.env는 각각 새 설정과 이전 설정의 완전한 셸 할당 파일이다. 같은 INV_RELEASE_COMPOSE_PROJECT, INV_POSTGRES_VOLUME, INV_MINIO_VOLUME과 각 판의 INV_CONFIG_VOLUME, INV_WORKER_CONFIG_VOLUME, 그 안의 구성 파일 사본과 해시를 따로 보관한다. 기존 볼륨의 파일을 덮어쓰지 않는다. 두 파일 모두 승인된 INV_RELEASE_SOURCE_SHA, INV_RELEASE_APPROVED_SHA, INV_RELEASE_BACKUP_RECEIPT와 배포 필수 변수를 포함한다. previous.env에는 이전 이미지 ID 목록인 INV_RELEASE_ROLLBACK_MANIFEST도 지정한다. 승인과 백업을 대조한 작업 창에서만 INV_RELEASE_EXECUTE=1을 허용한다.

current.env에는 INV_UPLOAD_TLS=1, INV_UPLOAD_CA_BUNDLE에 기존 신뢰 루트와 공개 CA를 합친 파일 경로, INV_UPLOAD_PROOF_DIR에 authority.json을 담는 디렉터리 경로를 지정한다. previous.env에는 이전 값(처음 전환이라면 INV_UPLOAD_TLS=0)을 명시한다. pc3-services.sh는 1일 때만 기본 구성에 deploy/release/pc3-upload-client.compose.yml을 더한다. 매번 같은 파일로 실행한다. 저장소 이미지와 데이터 볼륨이 현재 것과 다르면 중지한다.

먼저 관문을 켜고 새 설정을 확인한다. 이 단계는 서비스를 바꾸지 않는다.

```bash
bash -euo pipefail -c '
  gateway() { docker compose --env-file /etc/saintvision/upload/tls.env -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml "$@"; }
  gateway config --quiet
  gateway up -d
  set -a; . /etc/saintvision/upload/current.env; set +a
  bash deploy/release/pc3-services.sh config
'
```

위 블록이 0으로 끝나고 인증서와 쓰기 증거 및 정리 타이머를 검증한 뒤에만 다음 블록으로 적용한다.

```bash
bash -euo pipefail -c '
  set -a; . /etc/saintvision/upload/current.env; set +a
  bash deploy/release/pc3-services.sh up
  bash deploy/release/pc3-services.sh ps
'
```

인증서 만료를 매일 검사한다. 동일 CA 갱신 시 별도 보호 디렉터리 NEXT에 새 쌍을 두고 빈 보호 디렉터리 OLD를 확보한다. CA 교체라면 양쪽 CA를 먼저 신뢰하게 하고 클라이언트를 재생성한다. 파일 바인드에는 이전 inode가 남을 수 있다. 검사 전에는 기존 쌍을 보존한다. nginx가 새 쌍을 읽은 뒤 호스트와 컨테이너에서 일련번호와 실제 읽기를 대조한다.

만료 확인은 읽기만 한다. 남은 기간이 14일 미만이면 0이 아닌 코드로 끝난다.

```bash
bash -euo pipefail -c '
  set -a; . /etc/saintvision/upload/tls.env; set +a
  openssl x509 -in "${INV_UPLOAD_TLS_DIR:?}/fullchain.pem" -noout -enddate -checkend 1209600
'
```

교체는 갱신 작업 창에서만 [rotate-upload-tls.sh](rotate-upload-tls.sh)로 한다. 명령을 셸에 나누어 붙여 넣지 않는다. NEXT나 OLD가 없거나, OLD에 이미 인증서가 있거나, 새 인증서의 기간이나 이름이 맞지 않으면 아무것도 바꾸지 않고 멈춘다. 기존 쌍은 OLD에 복사해 원본과 대조한 뒤에만 바꾼다. 새 쌍의 확인이 실패하면 OLD로 되돌리고 0이 아닌 코드로 끝난다.

```bash
NEXT=/새/인증서/디렉터리 OLD=/빈/보호/디렉터리 bash deploy/intranet/storage/rotate-upload-tls.sh
```

마지막 줄이 `UPLOAD_TLS_ROTATE_OK`이고 종료 코드가 0일 때만 교체가 끝난 것이다. 그 뒤 컨테이너 대조나 기존 파일 읽기가 실패하면 OLD의 쌍을 NEXT로, 새 빈 디렉터리를 OLD로 지정해 같은 스크립트를 다시 실행한다. 이전 인증서의 남은 기간이 14일 미만이면 스크립트가 거절하므로 교체 창은 만료 14일보다 먼저 잡는다. 스크립트가 실패로 끝났으면 지금 제공 중인 인증서의 지문을 확인하기 전에 다시 실행하지 않는다.

전체 복귀는 7단계의 중단과 배출 후 이전 설정 볼륨의 해시와 이미지 목록을 확인하고 두 단계로 나누어 한다. 1단계가 하나라도 실패하면 멈추고 관문을 그대로 둔다.

```bash
# 1단계: 이전 설정으로 서비스 복귀
bash -euo pipefail -c '
  set -a; . /etc/saintvision/upload/previous.env; set +a
  : "${INV_RELEASE_ROLLBACK_MANIFEST:?}" "${INV_RELEASE_BACKUP_RECEIPT:?}"
  bash deploy/release/pc3-services.sh config
  bash deploy/release/pc3-services.sh rollback
  bash deploy/release/pc3-services.sh ps
'
```

2단계는 1단계가 0으로 끝나고, 이전 주소에서 기존 체크포인트를 읽었고(이전 설정의 userUploads가 true이면 올린 파일도 읽었고), 관문에 의존하는 서비스가 0건임을 확인한 뒤에만 실행한다. 업로드 타이머와 서비스 네 개를 먼저 멈춘다. 하나라도 inactive가 아니거나 상태를 읽지 못하면 관문을 멈추지 않는다. 쓰기 증거가 먼저 만료되면 정리 서비스가 `failed`로 남을 수 있다. 기록에서 원인이 증거 만료인지 확인한 뒤에만 `systemctl reset-failed sv-upload-maintain.service`를 실행하고 다시 확인한다.

```bash
# 2단계: 관문 중지
bash -euo pipefail -c '
  TLS_ENV_FILE="${TLS_ENV_FILE:-/etc/saintvision/upload/tls.env}"
  test -f "$TLS_ENV_FILE"
  for unit in sv-upload-maintain.timer sv-upload-writer.timer sv-upload-maintain.service sv-upload-writer.service; do
    state="$(systemctl show --property=ActiveState --value "$unit")"
    test "$state" = inactive || { echo "$unit: $state" >&2; exit 2; }
  done
  docker compose --env-file "$TLS_ENV_FILE" -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml stop upload-tls
'
```
