# PC3 노드 관찰과 일상 점검

## 01b-1 설치와 복귀

정식 상시 관찰은 PC3의 독립 서비스 `observer` 한 개가 맡는다. PC5의 외부 관측과 역할이 다르다. 전환 전에 기존 LAN 관찰 루프를 중지하고 재시작 등록도 해제한다. `tools/lan_pilot.py observe --once`는 점검 때만 쓴다. 같은 DB와 테넌트의 연속 실행은 PostgreSQL 세션 잠금 하나를 공유한다. 중복이면 후발 실행이 종료된다. DB 연결이 끊어지면 `observer-db`와 `overdueOnline`의 null 값을 남기고 실패 후 1초마다 다시 연결한다. 잠금을 다시 얻고 DB 검사를 통과해야 관찰한다. 잠금 확인 SQL 제한은 1.5초다. 세션을 유지하는 직접 연결을 쓴다. 거래 단위 연결 풀은 사용하지 않는다.

1. 승인 SHA의 `deploy/Dockerfile.backend` 이미지로 같은 Compose 프로젝트의 control-plane, worker, observer를 사전에 준비한다. 등록한 5개 이하의 노드 채널이 PC3 컨테이너에서 접근 가능한지 점검한다. 호스트의 loopback 주소는 컨테이너에서 다른 대상을 가리킨다.
2. 기존 발급 절차로 준비한 worker.json의 tenantId와 TLS 세 파일을 사용한다. 보호된 Linux 호스트에서 기존 worker의 비소유자 inv_kernel 런타임 접속 문자열을 psycopg 형식으로 소유자만 읽을 수 있는 0600 파일에 준비한다. 값은 명령행이나 작업 기록에 남기지 않는다. 기존 설정 준비 명령에 아래 옵션까지 한 번에 넣는다. 세 볼륨 모두 새 이름을 사용한다.

```bash
python tools/prepare_server_config.py --directory "$PRIVATE_CONFIG_DIR" \
  --volume "$INV_CONFIG_VOLUME" --worker-volume "$INV_WORKER_CONFIG_VOLUME" \
  --image "$BACKEND_IMAGE_ID" --observer-dsn-file "$PRIVATE_RUNTIME_DSN_FILE"
```

3. worker 볼륨 이름 뒤에 `-observer`를 붙인 별도 볼륨에 테넌트 설정, CA, 클라이언트 인증서, 키, 접속 파일만 복사한다. UID 65532 전용이며 읽기 전용으로 연결한다. 기존 계정은 관찰에 필요한 범위보다 권한이 넓다. 전용 최소 권한 역할은 다음 판 과제다.
4. DB 이관 전에 쓰기 폴더와 세 설정 볼륨을 준비하고 후보의 `bash deploy/release/pc3-services.sh preflight`를 실행한다. 실패하면 이관을 중단하고, 데이터 컨테이너 재생성이 필요하면 백업과 중단 시간을 먼저 검토한다.
   DB 이관과 복구 번호 확인 뒤 [일반 절차](README.md)의 preflight와 up을 수행한다. preflight가 관찰 서비스, 구성 볼륨, 인증서와 키, 테넌트, 복구 번호 또는 DB 확인에 실패하면 중단한다. 노드가 꺼져 있어도 사전 확인은 가능하다. 기동 후 아래 상태, JSON 집계와 프로젝트 API에서 대상 노드의 실제 신호 갱신까지 확인한 뒤 배정을 연다.

```bash
bash deploy/release/pc3-services.sh ps
docker inspect --format '{{.State.Health.Status}} {{.RestartCount}}' saintvision-observer
docker logs --tail 20 saintvision-observer
```

정상 검사는 5초 대기하고 조회 제한은 5초다. 마지막 신호가 45초를 넘으면 이탈로 판정한다. overdueOnline이 양수이거나 반복되는 검사 오류는 즉시 조사한다. 건강 검사는 최근 30초 안에 검사 회차가 끝났는지만 확인한다. 모든 장비가 응답했다는 뜻은 아니다. 비정상 종료 후 자동 재시작하며 unhealthy만으로는 재시작하지 않는다. 로그는 PC3 Docker 데이터 루트 아래 local 드라이버가 관리하고 파일당 5 MiB, 최대 4개다. 원시 로그 파일을 직접 열지 않는다.

설치와 교체 때마다 `openssl x509 -in "$CLIENT_CERT" -noout -enddate`로 발급받은 클라이언트 인증서의 UTC 만료일을 읽고, 만료 7일 전까지의 교체 예정일과 담당자를 점검표에 기록한다. `CLIENT_CERT`는 worker.json의 certificate_file에 대응하는 발급 원본 경로다. 매일 예정일과 로그를 대조한다. 잔여 기간이 7일 미만이면 `certificateExpiring`이 true로 표시된다. 만료되면 `observer-certificate`로 멈춘다. `observer-duplicate`는 중복 실행, `observer-db`는 접속 설정 또는 DB 오류, `observer-certificate`는 인증서나 키 오류다.

인증서 교체는 기존 절차의 신구 허용 기간에 새 파일과 새 이름으로 세 볼륨을 준비하고 새 환경에서 preflight와 up을 한다. 변경된 볼륨으로 컨테이너가 재생성돼야 TLS를 다시 읽는다. 새 컨테이너와 관측 성공을 확인한 뒤에만 이전 인증서를 철회한다. 단순 restart로 볼륨 이름은 바뀌지 않는다.

중단할 때는 승인된 `pc3-services.sh stop`으로 함께 정지한다. 이전 설정 볼륨을 지정한 previous.env에서 `INV_RELEASE_ROLLBACK_MANIFEST`를 설정하고 `pc3-services.sh preflight`, `pc3-services.sh rollback` 순서로 실행한다. 기본값은 다섯 서비스다. 관찰 서비스가 없던 종전 네 서비스 판으로 복귀할 때만 이전 manifest와 함께 두 명령 모두 `INV_RELEASE_LEGACY_FOUR=1`을 지정한다. 이때 관찰 볼륨과 인증서 검사를 건너뛰고 관찰 중지 경고를 출력한다. 되돌리기는 observer를 중지하며, 정상 관측을 확인하기 전에는 배정을 열지 않는다. 복귀 후 두 변수를 해제한다.

## PC3 로컬 경보와 저장소 점검

Linux systemd 예시다. 설치 경로는 읽기 가능한 승인 코드 `/opt/saintvision/current`와 의존성을 설치한 `/opt/saintvision/venv`다. 관리자만 읽을 수 있는 0600 파일 `/etc/saintvision/alarm.dsn`에 기존 inv_kernel 런타임 로그인용 PostgreSQL 접속 URL, `alarm.tenant`에 대상 조직 UUID를 넣는다. 소유자나 RLS 우회 계정을 쓰지 않는다. 읽을 수 없는 항목은 unknown으로 남기고 권한을 임의로 늘리지 않는다. 한 조직 기준이다.

```bash
sudo install -m 0644 deploy/release/sv-alarm-check.{service,timer} /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/sv-alarm-check.{service,timer}
sudo systemctl daemon-reload
sudo systemctl enable --now sv-alarm-check.timer
systemctl is-enabled sv-alarm-check.timer
systemctl is-active sv-alarm-check.timer
systemctl list-timers --all sv-alarm-check.timer
sudo journalctl -u sv-alarm-check.service --since '3 minutes ago' --no-pager
```

2분 뒤 서로 다른 분의 JSON 결과가 두 개 이상인지 확인한다. 0은 평가한 범위의 정상, 1은 경보, 2는 미확인이다. 실패, 누락, unknown과 평가 불가 항목을 정상으로 계산하지 않는다. 로컬 저널의 보존 한도와 접근 권한을 확인한다. 외부 전달은 없다. 되돌리기 전 `sudo systemctl disable --now sv-alarm-check.timer`와 `sudo systemctl stop sv-alarm-check.service`로 멈춘다.

매분 검사에 쓰는 inv_kernel은 inv.tenants, inv.nodes, public.storage_checks를 읽고 0037에서 부여한 public.storage_contributions의 tenant_id, contribution_id, status 열을 사용한다. 조직 격리와 세 열의 읽기 권한을 모두 확인한 뒤 체크섬과 검사 누락을 판정한다. 파티션 잔여 기간, 노드 이탈 지연과 시계 오차도 자동 판정한다. 백업과 복원은 이 계정이 읽지 못해 `dailyNotEvaluated`로 표시한다. inv_app은 public.storage_checks, storage_contributions, backup_records, recovery_drills를 읽지만 inv.tenants와 inv.nodes는 읽지 못한다. 두 역할을 합치거나 새 권한을 부여하지 않는다.

PC3 일일 점검에서는 운영자가 대상 조직을 확인한 뒤 기존 업무 계정으로 같은 조직의 백업 검증 실패와 복원 훈련 미통과를 대조한다. 매분 검사에서 체크섬이 미확인이면 최근 7일 저장소 체크섬 불일치와 활성 제공 폴더 검사 누락도 대조한다. 검사 기록이 없거나 조직을 확인하지 못했으면 미확인으로 기록한다. 자동 검사 결과 0만으로 일일 점검을 대체하지 않는다.

하루 한 번 PC3에서 승인 저장소 루트로 이동하고 기동 때의 Compose 환경과 `INV_RELEASE_COMPOSE_PROJECT`, `INV_RECOVERY_EPOCH`, `INV_RUNTIME_DSN`을 불러온다. 대상 조직 UUID를 `TENANT_ID`로 export한다. 아래 명령은 API 볼륨의 /run/saintvision/api.json에서 objectStore만 비공개 임시 파일로 추출한다. credentialFile은 같은 읽기 전용 볼륨 안의 경로여야 한다. /app에서 도구에 필요한 INV_DATABASE_URL을 커널 접속값으로 지정한다. 아래 조회만 한다. remaining이 양수이거나 조회가 실패하면 담당자가 게시와 저장소 상태를 조사한다. 자동 재처리는 하지 않는다. 업로드의 30초 증거 및 1분 정리는 [별도 절차](../intranet/user-file-uploads.md)를 따른다.

<!-- daily-check -->
```bash
docker compose -p "$INV_RELEASE_COMPOSE_PROJECT" -f docker-compose.prod.yml \
  run --rm -T --no-deps --pull never -e TENANT_ID control-plane sh -ec '
    cd /app
    export PYTHONPATH=/app/src:/app/services/control-plane/src
    export INV_DATABASE_URL="$INV_RUNTIME_DSN"
    umask 077
    STORE_JSON="$(mktemp)"
    trap "rm -f -- \"$STORE_JSON\"" EXIT
    python -c "import json,os; print(json.dumps(json.load(open(os.environ[\"INV_API_CONFIG\"]))[\"configurationReadiness\"][\"objectStore\"]))" > "$STORE_JSON"
    python tools/reconcile_storage_parts.py --tenant "$TENANT_ID" --epoch "$INV_RECOVERY_EPOCH" --object-store "$STORE_JSON"
  '
```
