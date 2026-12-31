# PC3 노드 관찰과 일상 점검

## 01b-1 설치와 복귀

정식 상시 관찰은 PC3의 독립 서비스 `observer` 한 개가 맡는다. PC5의 외부 관측과 역할이 다르다. 전환 전에 기존 LAN 관찰 루프를 중지하고 재시작 등록도 해제한다. `tools/lan_pilot.py observe --once`는 점검 때만 쓴다. 같은 DB와 테넌트의 연속 실행은 PostgreSQL 세션 잠금 하나를 공유한다. 중복이면 후발 실행이 종료된다. DB 연결이 끊어지면 다음 검사 전에 종료하므로 세션을 유지하는 직접 연결을 쓴다. 거래 단위 연결 풀은 사용하지 않는다.

1. 승인 SHA의 `deploy/Dockerfile.backend` 이미지로 같은 Compose 프로젝트의 control-plane, worker, observer를 사전에 준비한다. 등록한 5개 이하의 노드 채널이 PC3 컨테이너에서 접근 가능한지 점검한다. 호스트의 loopback 주소는 컨테이너에서 다른 대상을 가리킨다.
2. 기존 발급 절차로 준비한 worker.json의 tenantId와 TLS 세 파일을 사용한다. 보호된 Linux 호스트에서 기존 worker의 비소유자 inv_kernel 런타임 접속 문자열을 psycopg 형식으로 소유자만 읽을 수 있는 0600 파일에 준비한다. 값은 명령행이나 작업 기록에 남기지 않는다. 기존 설정 준비 명령에 아래 옵션까지 한 번에 넣는다. 세 볼륨 모두 새 이름을 사용한다.

```bash
python tools/prepare_server_config.py --directory "$PRIVATE_CONFIG_DIR" \
  --volume "$INV_CONFIG_VOLUME" --worker-volume "$INV_WORKER_CONFIG_VOLUME" \
  --image "$BACKEND_IMAGE_ID" --observer-dsn-file "$PRIVATE_RUNTIME_DSN_FILE"
```

3. worker 볼륨 이름 뒤에 `-observer`를 붙인 별도 볼륨에 테넌트 설정, CA, 클라이언트 인증서, 키, 접속 파일만 복사한다. UID 65532 전용이며 읽기 전용으로 연결한다. 기존 계정은 관찰에 필요한 범위보다 권한이 넓다. 전용 최소 권한 역할은 다음 판 과제다.
4. DB 이관과 복구 번호 확인 뒤 [일반 절차](README.md)의 preflight와 up을 수행한다. preflight가 관찰 서비스, 구성 볼륨, 인증서와 키, 테넌트, 복구 번호 또는 DB 확인에 실패하면 중단한다. 노드가 꺼져 있어도 사전 확인은 가능하다. 기동 후 아래 상태, JSON 집계와 프로젝트 API에서 대상 노드의 실제 신호 갱신까지 확인한 뒤 배정을 연다.

```bash
bash deploy/release/pc3-services.sh ps
docker inspect --format '{{.State.Health.Status}} {{.RestartCount}}' saintvision-observer
docker logs --tail 20 saintvision-observer
```

정상 검사는 5초 대기하고 조회 제한은 5초다. 마지막 신호가 45초를 넘으면 이탈로 판정한다. overdueOnline이 양수이거나 반복되는 검사 오류는 즉시 조사한다. 건강 검사는 최근 30초 안에 검사 회차가 끝났는지만 확인한다. 모든 장비가 응답했다는 뜻은 아니다. 비정상 종료 후 자동 재시작하며 unhealthy만으로는 재시작하지 않는다. 로그는 PC3 Docker 데이터 루트 아래 local 드라이버가 관리하고 파일당 5 MiB, 최대 4개다. 원시 로그 파일을 직접 열지 않는다.

인증서 교체는 기존 절차의 신구 허용 기간에 새 파일과 새 이름으로 세 볼륨을 준비하고 새 환경에서 preflight와 up을 한다. 변경된 볼륨으로 컨테이너가 재생성돼야 TLS를 다시 읽는다. 새 컨테이너와 관측 성공을 확인한 뒤에만 이전 인증서를 철회한다. 단순 restart로 볼륨 이름은 바뀌지 않는다.

중단할 때는 승인된 `pc3-services.sh stop`으로 함께 정지한다. 되돌리기에서는 observer를 먼저 멈추고 이전 5개 서비스의 고정 이미지와 이전 볼륨을 쓴다. 이전 4개 서비스만 있던 판은 observer를 정지한 채 복귀한다. 해당 판의 승인된 기존 관측 방법으로 정상 신호를 확인하기 전에는 배정을 열지 않는다. 이전 판의 환경에 관찰 볼륨이 없다면 이전 판의 사전 점검을 사용한다.

## PC3 로컬 경보와 저장소 점검

Linux systemd 예시다. 설치 경로는 읽기 가능한 승인 코드 `/opt/saintvision/current`와 의존성을 설치한 `/opt/saintvision/venv`다. 관리자만 읽을 수 있는 0600 파일 `/etc/saintvision/alarm.dsn`에 승인된 PostgreSQL 읽기 접속 URL, `alarm.tenant`에 대상 조직 UUID를 넣는다. 소유자나 RLS 우회 계정을 쓰지 않는다. 읽을 수 없는 항목은 unknown으로 남기고 권한을 임의로 늘리지 않는다. 한 조직 기준이다.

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

하루 한 번 PC3에서 기존 런타임 환경으로 아래 조회만 한다. remaining이 양수이거나 조회가 실패하면 담당자가 게시와 저장소 상태를 조사한다. 자동 재처리는 하지 않는다. 업로드의 30초 증거 및 1분 정리는 [별도 절차](../intranet/user-file-uploads.md)를 따른다.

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
