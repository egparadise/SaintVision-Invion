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
7. 긴급 중단은 신규 업로드 시작을 막고 처리 중인 업로드를 확인한다. userUploads를 false로 되돌린 새 설정으로 제어 서버를 교체한다. 미완료 정리와 기존 파일 읽기에 필요한 공급자, 증거 갱신, 정리 작업은 유지한다. TLS까지 되돌릴 때는 쓰기와 전송을 모두 비우고 이전 설정·신뢰 번들·볼륨으로 API와 worker를 함께 복원한다. 같은 버킷의 기존 판본을 읽는지 확인한 뒤에만 위 전용 프로젝트에서 stop upload-tls를 실행한다. 볼륨과 증거 원장은 삭제하지 않는다.

GitHub 52810438796은 격리된 테스트용 인증서로 정상 경로와 동일 CA의 다른 DNS SAN 거절을 확인했다. 실제 장비 인수와 구분한다.

## PC3 전환과 복귀 명령

설치 전에 Docker Engine 28 이상과 다른 PC에서 9444와 9000에 접속할 수 없음을 확인한다. 저장소 주소가 바뀌면 기존 체크포인트와 파일 읽기도 관문을 사용한다. 관문 중단이나 인증서 만료는 이들까지 중단시킨다. 관문 단일 요청 상한은 64 MiB다. 포털의 사용자 조각 한도는 16 MiB로 유지한다. 격리 실행 52812468974에서 16 MiB + 1바이트와 정확히 64 MiB의 스냅샷 확정과 재조회, 잘못된 인증서 거절을 확인했다.

저장소 루트에서 전용 관리자 셸을 쓴다. /etc/saintvision/upload 아래에 root 전용 0600 파일을 보존한다. tls.env에는 INV_UPLOAD_PROXY_IMAGE, INV_UPLOAD_TLS_DIR, INV_UPLOAD_NETWORK, INV_UPLOAD_CA를 둔다. current.env와 previous.env는 각각 새 설정과 이전 설정의 완전한 셸 할당 파일이다. 같은 INV_RELEASE_COMPOSE_PROJECT, INV_POSTGRES_VOLUME, INV_MINIO_VOLUME과 각 판의 INV_CONFIG_VOLUME, INV_WORKER_CONFIG_VOLUME, 그 안의 구성 파일 사본과 해시를 따로 보관한다. 기존 볼륨의 파일을 덮어쓰지 않는다. 두 파일 모두 승인된 INV_RELEASE_SOURCE_SHA, INV_RELEASE_APPROVED_SHA, INV_RELEASE_BACKUP_RECEIPT와 배포 필수 변수를 포함한다. previous.env에는 이전 이미지 ID 목록인 INV_RELEASE_ROLLBACK_MANIFEST도 지정한다. 승인과 백업을 대조한 작업 창에서만 INV_RELEASE_EXECUTE=1을 허용한다.

current.env에는 INV_UPLOAD_TLS=1, INV_UPLOAD_CA_BUNDLE에 기존 신뢰 루트와 공개 CA를 합친 파일 경로, INV_UPLOAD_PROOF_DIR에 authority.json을 담는 디렉터리 경로를 지정한다. previous.env에는 이전 값(처음 전환이라면 INV_UPLOAD_TLS=0)을 명시한다. pc3-services.sh는 1일 때만 기본 구성에 deploy/release/pc3-upload-client.compose.yml을 더한다. 매번 같은 파일로 실행한다. 저장소 이미지와 데이터 볼륨이 현재 것과 다르면 중지한다.

```bash
set -eu
gateway() { docker compose --env-file /etc/saintvision/upload/tls.env -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml "$@"; }
release() (
  set -a
  . "/etc/saintvision/upload/$1.env"
  set +a
  bash deploy/release/pc3-services.sh "$2"
)
gateway config --quiet
gateway up -d
release current config
# 인증서와 쓰기 증거 및 정리 타이머를 검증한 뒤에만 적용
release current up
release current ps
```

인증서 만료를 매일 검사한다. 동일 CA 갱신 시 별도 보호 디렉터리 NEXT에 새 쌍을 두고 빈 보호 디렉터리 OLD를 확보한다. CA 교체라면 양쪽 CA를 먼저 신뢰하게 하고 클라이언트를 재생성한다. 파일 바인드에는 이전 inode가 남을 수 있다. 검사 전에는 기존 쌍을 보존한다. nginx가 새 쌍을 읽은 뒤 호스트와 컨테이너에서 일련번호와 실제 읽기를 대조한다.

```bash
set -a
. /etc/saintvision/upload/tls.env
set +a
cert="$INV_UPLOAD_TLS_DIR"
openssl x509 -in "$cert/fullchain.pem" -noout -enddate -checkend 1209600
# 갱신 작업 창에서만 아래 수행
openssl x509 -in "$NEXT/fullchain.pem" -noout -checkend 1209600 || exit 1
openssl x509 -in "$NEXT/fullchain.pem" -noout -checkhost storage.sv.internal | grep -F " does match certificate" || exit 1
cp -p "$cert/fullchain.pem" "$cert/key.pem" "$OLD/"
rotate() {
  install -m 0600 "$1/key.pem" "$cert/key.pem" &&
  install -m 0644 "$1/fullchain.pem" "$cert/fullchain.pem" &&
  gateway exec -T upload-tls nginx -t &&
  gateway exec -T upload-tls nginx -s reload
}
probe() {
  curl --noproxy '*' --resolve storage.sv.internal:9444:127.0.0.1 --cacert "$INV_UPLOAD_CA" --fail --silent --show-error https://storage.sv.internal:9444/minio/health/live &&
  openssl s_client -connect 127.0.0.1:9444 -servername storage.sv.internal </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256 | grep -Fx "$(openssl x509 -in "$1/fullchain.pem" -noout -fingerprint -sha256)"
}
if ! (rotate "$NEXT" && sleep 2 && probe "$NEXT"); then
  rotate "$OLD" && sleep 2 && probe "$OLD"
  exit 1
fi
```

위 INV_UPLOAD_CA는 2단계 공개 CA 경로다. 컨테이너 대조나 기존 파일 읽기가 실패해도 같은 셸에서 `rotate "$OLD" && sleep 2 && probe "$OLD"`로 복귀한다. 전체 복귀는 7단계의 중단과 배출 후 이전 설정 볼륨의 해시와 이미지 목록을 확인하고 다음 순서로 한다.

```bash
release previous config
release previous rollback
release previous ps
# 이전 주소에서 기존 파일과 체크포인트 읽기 성공 및 관문 의존성 0건 확인 후에만 별도 실행
docker compose --env-file /etc/saintvision/upload/tls.env -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml stop upload-tls
```
