# 역할별 최종 제품 배포

파일 업로드를 켜기 전에 [쓰기 권한 증거 갱신과 정리 작업](../intranet/user-file-uploads.md)을 설치한다.

이 자산은 합성 배포 경로다. 실제 PC·운영 DB·노드 mTLS·로그인 14판을 자동 변경하지 않는다.

## 소유권과 기동 순서

1. 로그인 이전 전에는 PC3 기존 HTTPS 관문이 `cp.sv.lan:443`을 소유하고 PC2/PC3 기존 IdP가 로그인 경로를 소유한다. 새 portal virtual host는 아직 공개하지 않는다.
2. PC5 로그인 공개 전에는 PC5 로그인 관문이 `idp.sv.lan:443`과 내부 9443을 소유하고 PC3 관문은 `cp.sv.lan:443`만 공개한다. Node mTLS listener와 인증서는 바꾸지 않는다.
3. PC5 로그인 공개와 실제 새 로그인·보호 API 성공 뒤에만 PC3 기존 관문에서 `portal.sv.lan:443` virtual host를 연다. PC5에는 Compose web이나 별도 443 portal을 띄우지 않는다.
4. PC3 관문 프로세스 하나만 두 hostname을 구별한다. 모르는 Host는 444로 거절한다. CP, default, portal 인증서 경로는 각각 템플릿 변수로 주입한다.
5. PC5는 로그인·관측만 유지한다. portal만 다른 호스트로 옮길 수 있도록 portal 설정과 CP 설정을 분리하고, PC5 이전 시에는 CP로의 HTTPS upstream과 CA 검증을 사용한다.

[PC3 관찰 서비스 설치·교체·중지와 경보 점검](pc3-observer.md)을 함께 적용한다.

## PC3 backend와 기존 볼륨 보호

`pc3-services.sh`는 web을 제외하고 `postgres minio control-plane worker observer`만 다룬다. 모든 호출은 `INV_RELEASE_COMPOSE_PROJECT`를 명시해 디렉터리 이름에 의존하지 않는다. `config`와 `ps`는 읽기 전용이다.

`docker-compose.prod.yml`의 `postgres_data`와 `minio_data`는 external volume이며 실제 이름은 다음 필수 환경 변수로만 받는다. 저장소에 운영 볼륨 이름을 넣지 않는다.

- `INV_POSTGRES_VOLUME`
- `INV_MINIO_VOLUME`
- `INV_CONFIG_VOLUME`
- `INV_WORKER_CONFIG_VOLUME`

기존 저장소 서버를 교체하지 않는다. 운영자는 변경 전에 보호된 셸에서 다음 두 결과를 대조한다. 출력은 비공개 작업 기록에만 보관한다.

```bash
docker inspect --type container --format '{{.Image}}' saintvision-minio
docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$(docker inspect --type container --format '{{.Image}}' saintvision-minio)"
```

현재 서버의 RepoDigests 중 승인된 `저장소@sha256:소문자16진수64자리`를 `INV_MINIO_IMAGE`에 지정한다. current.env와 previous.env에 같은 값을 넣는다. 태그, 로컬 이미지 ID만 있는 경우, 확인할 수 없는 볼륨은 중단 사유다. 서버 이미지 변경은 별도 백업과 승인이 필요하다. 구성 검사만 하는 `config`와 실제 대조를 하는 `preflight`를 구분한다. Compose를 직접 기동하면 이 대조가 실행되지 않으므로 아래 스크립트로만 배포한다.

감사용 mc는 서버와 별개로 `docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629`를 미리 적재한다. `preflight`는 두 이미지의 로컬 존재와 서버 ID를 검사한다. 누락 시 설치를 중단한다. 업로드를 켜기 전에는 [내부 TLS 절차](../intranet/storage/upload-tls.md)에 따라 감사 명령이 현재 서버에서 실제로 성공하는지도 확인한다.

`up`과 `rollback`은 Compose 기동 전에 두 볼륨의 존재, 실행 중인 기존 PostgreSQL·MinIO 컨테이너의 volume binding, `saintvision` DB와 `inv` 스키마를 확인한다. 다른 폴더 실행, 볼륨 부재·불일치, 빈 DB, 다른 DB는 아무 서비스도 띄우지 않고 거절한다. 별도 호스트 DB나 컨테이너를 추정해 새 PostgreSQL을 띄우지 않는다.

<a id="pc3-data"></a>
### PC3 데이터 준비와 복구

정상일 때 `docker inspect --type container --format '{{.Image}}' saintvision-postgres`로 읽은 전체 sha256 ID를 배포 승인 자료에 보관하고 복구 시 `INV_POSTGRES_IMAGE_ID`로 지정한다. 중단 뒤에 읽은 값을 승인값으로 대신 쓰지 않는다. 빈 PC의 첫 설치는 이 경로에서 지원하지 않는다.

신규 쓰기와 작업을 막고 진행 중 작업을 비운 뒤 API와 worker 등 모든 쓰기 주체의 동결을 별도로 확인한다. 같은 동결 구간 안에서 DB, MinIO와 다음 세 폴더를 함께 백업한다. DB 전용 도구만으로는 이 백업이 완성되지 않는다. 기존 다른 위치의 데이터가 있으면 먼저 그 자료도 보관하고 이관을 확인한다.

- `working`에는 편집 중인 파일, `objects`에는 로컬 결과와 저장점이 있다. `restore`의 세대도 `inv.workspace_restores` 영수증이 참조하므로 함께 보관한다.
- 암호화한 별도 저장소에 새 비공개 디렉터리를 만들고 폴더별로 `sudo tar --numeric-owner -C /var/lib/saintvision -cf - working > "$BACKUP/working.tar"`를 실행한다. objects와 restore도 각각 같은 방식으로 보관한다. 파일 생성 실패, tar 비정상 종료, 목록 검사 실패 시 중단한다. `sha256sum "$BACKUP/working.tar"` 등으로 각 아카이브 바이트의 해시를 계산해 별도 보관하고 이송 후 다시 대조한다.
- 기존 영수증에 `workspaceData` 객체를 추가한다. 키는 `working`, `objects`, `restore` 세 개다. 각각 `{"state":"backed-up","archiveSha256":"<소문자 64자리>"}`를 넣는다. 첫 갱신 직전 경로가 실제로 없었고 이전 저장 자료도 없던 항목만 `{"state":"absent-before-first-upgrade"}`로 기록한다. 읽기 실패, 비어 있는 디렉터리, 누락된 백업에는 쓸 수 없다. 이 표기는 과거 기록으로 보존하며 `recover-data`에서만 허용한다. 첫 갱신도 폴더 준비 후에는 빈 상태까지 포함해 세 폴더를 백업하고 영수증을 갱신한다.
- DB와 두 저장소 서비스의 최근 기동 후 같은 동결 구간에서 모든 백업이 끝난 UTC 시각을 `backupCompletedAt`에 기록한다. 예를 들어 `date -u +%FT%T.%6NZ` 출력을 쓴다. `up`과 `rollback`은 데이터 서비스의 최근 시작보다 이른 영수증을 거절한다. 정전이나 stop 직후에는 마지막 정상 영수증으로 `recover-data`까지만 실행하고, 두 서비스가 준비되면 쓰기를 계속 차단한 채 DB, MinIO, 세 폴더의 새 백업을 만들어 영수증을 교체한다.
- 로컬 아카이브는 영수증과 같은 폴더 또는 명시한 `INV_WORKSPACE_BACKUP_DIR`의 working.tar, objects.tar, restore.tar다. 파일이 있으면 해시가 일치해야 한다. 파일이 없으면 미대조 경고가 나오며 별도 보관처에서 직접 대조한 뒤 진행한다.
- 자료 복원이 필요하면 서비스 쓰기를 계속 차단한 채 같은 시점 DB와 MinIO를 복원하고, 해시가 일치한 세 아카이브를 별도의 빈 경로에 `sudo tar --numeric-owner -xpf "$BACKUP/working.tar" -C "$STAGING"` 등으로 풀어 대조한다. 다른 시점 파일과 섞지 말고 현 자료를 따로 보존한 뒤 확인된 트리로 교체한다. 처음부터 없던 항목은 빈 폴더로 준비한다. 이미지 rollback 자체는 데이터를 복원하지 않는다.

백업 후 설정 준비 전에 `sudo bash deploy/release/prepare-workspace-data.sh`를 실행한다. 루트는 root 소유 0711, 세 하위 폴더는 65532:65532 소유 0700이다. API에 세 폴더, worker에 objects만 쓰기 가능하며 설정은 읽기 전용이다. `workingRoot`는 `/var/lib/saintvision/working`이다.

명시적으로 멈춘 뒤에는 아래 순서를 따른다. 각 명령이 실패하면 중지한다. 준비 중이면 준비 조회만 반복한다.

```bash
bash deploy/release/pc3-services.sh recover-data &&
docker exec saintvision-postgres pg_isready -U postgres -d saintvision &&
curl -fsS http://127.0.0.1:9000/minio/health/live
```

위 확인이 모두 성공한 뒤에만 새 백업과 영수증을 준비하고 다음 명령을 실행한다.

```bash
bash deploy/release/pc3-services.sh preflight &&
bash deploy/release/pc3-services.sh up
```

`recover-data`는 기존 컨테이너만 시작한다. `up`과 `rollback`에서 데이터 구성이 다르면 변경 사유를 확인하고 중단 시간을 승인받는다. 해당 명령 앞에만 `INV_RECREATE_DATA=postgres`, `INV_RECREATE_DATA=minio` 또는 `INV_RECREATE_DATA='postgres minio'`를 실제 변경 목록과 정확하게 맞춰 지정한다. 상시 환경에 저장하지 않는다. 첫 갱신의 주석 파일 마운트 제거도 교체에 해당한다.

`recover-data`, `up`, `rollback`, `stop`은 다음 승인 입력이 필요하다.

- `INV_RELEASE_EXECUTE=1`
- `INV_RELEASE_SOURCE_SHA`와 `INV_RELEASE_APPROVED_SHA`가 같은 전체 소문자 SHA
- `role-release-backup:1` JSON `INV_RELEASE_BACKUP_RECEIPT`: `status=completed`, 승인 SHA, `database=saintvision`, 두 기존 볼륨 이름이 모두 일치

**되돌린 뒤에는 보관 DB 제거 절차가 승인될 때까지 재진행하지 않는다.** 이번 후보의 재진행 예행은 일회용 합성 환경에서만 수행한다.

먼저 `public.alembic_version`을 읽어 지금 DB의 판을 확인한다. 아래 두 경우만 진행하고, 다른 판이면 중단하고 담당자에게 알린다.

- 처음부터 `0074_device_withdrawal`이면 그대로 진행한다.
- `0068_first_workspace_intent`이면 제품 밖의 승인된 전용 도구로 0068 원본과 대조한 뒤 변환한다. 변환 결과가 `0072_slo_reader` 한 행인지 확인하고, 후보의 `0073_failure_evidence`와 `0074_device_withdrawal`을 순서대로 적용한다.

처음 읽은 값이 `0072_slo_reader`이면 이 도구로 방금 변환했다는 기록이 없는 한 받지 않는다. 창설 원본을 추출하기 전에는 `0074_device_withdrawal` 한 행인지 다시 확인한다. 판 번호만 바꿔 적지 않는다.

**DB 이전 전에** 후보 체크아웃에서 변경 이유, 백업과 중단 승인을 확인하고 책임자가 승인한 재생성 목록을 같은 셸에 기록한다. 첫 갱신은 `APPROVED_RECREATE=postgres`, 이전 네 서비스로 되돌린 뒤의 재진행 예행은 `APPROVED_RECREATE='postgres minio'`다. 아래 블록을 별도로 실행한다. 종료 코드가 0이고 마지막 줄이 `PRE_MIGRATION_LIST_CONFIRMED`일 때만 DB 이전을 시작한다. 다른 값이 나오면 중단한다.

```bash
bash -euo pipefail -c '
  unset INV_RELEASE_ROLLBACK_MANIFEST INV_RELEASE_LEGACY_FOUR INV_RECREATE_DATA
  case "$1" in postgres|"postgres minio") ;; *) echo "승인할 수 없는 목록" >&2; exit 2 ;; esac
  preview=$(bash deploy/release/pc3-services.sh preflight 2>&1) || { echo "$preview" >&2; exit 2; }
  echo "$preview"
  test "$(grep -c "^Data recreation " <<< "$preview")" = 1 || exit 2
  grep -Fxq "Data recreation required. Review backup and outage before INV_RECREATE_DATA='\''$1'\''." <<< "$preview" || exit 2
  echo PRE_MIGRATION_LIST_CONFIRMED
' _ "${APPROVED_RECREATE:?승인 목록 필요}" </dev/null
```

이전 후에도 `APPROVED_RECREATE`를 바꾸지 않는다. 아래 기동 블록은 같은 목록을 다시 확인한 경우에만 up 한 번에 적용한다. 재생성이 필요 없는 일반 기동은 이 절차 밖에서 `Data recreation not required.`를 확인하고 동의 변수 없이 실행한다.

```bash
bash -euo pipefail -c "$(cat <<'CANDIDATE'
unset INV_RELEASE_ROLLBACK_MANIFEST INV_RELEASE_LEGACY_FOUR INV_RECREATE_DATA
expected="${1:?approved pre-migration list required}"
case "$expected" in postgres|"postgres minio") ;; *) exit 2 ;; esac
bash deploy/release/pc3-services.sh config
preview=$(bash deploy/release/pc3-services.sh preflight 2>&1) || { echo "$preview" >&2; exit 2; }
echo "$preview"
test "$(grep '^Data recreation ' <<< "$preview")" = "Data recreation required. Review backup and outage before INV_RECREATE_DATA='$expected'." || exit 2
bash deploy/release/pc3-services.sh ps
INV_RECREATE_DATA="$expected" bash deploy/release/pc3-services.sh up
for service in postgres minio control-plane worker observer; do
  test "$(docker inspect --format '{{.State.Running}}' "saintvision-$service")" = true
done
echo CANDIDATE_UP_CONFIRMED
CANDIDATE
)" _ "${APPROVED_RECREATE:?DB 이전 전 승인 목록 필요}" </dev/null
```

마지막 줄에 `CANDIDATE_UP_CONFIRMED`가 없으면 실패로 처리한다. 이후 준비 상태와 명세를 별도로 대조한다.

이미지 rebuild와 pull은 `--no-build --pull=never`로 차단한다. migration, DB 생성, volume 생성·삭제는 실행하지 않는다. migration은 별도 백업 확인과 명시적 `INV_MIGRATION_DSN`이 있는 운영자 명령으로만 실행한다.

### PC3 부팅 뒤 배정을 열기 전 확인

운영자는 작업 전에 복귀 확인 마감 시각과 보고 담당자를 기록한다. 부팅 뒤에는 배정을 닫아 둔다. 포털의 정적 화면은 DB에 연결되지 않아도 먼저 열릴 수 있다. 다음 순서로 새 결과를 확인한다.

1. `bash deploy/release/pc3-services.sh ps`로 다섯 서비스를 확인한다. 승인된 런타임 연결로 DB에서 `SELECT 1`이 성공하고 MinIO의 로컬 `/minio/health/live`와 HTTPS 관문의 control-plane `/readyz`가 성공해야 한다. 기존 443 관문의 인증서와 포털도 아래 관문 절차로 확인한다.
2. 시간 동기화와 `systemctl is-active saintvision-node.service`를 확인한다. [관찰 서비스 점검](pc3-observer.md)에 따라 observer가 healthy이고 오류가 없으며, 인증된 `GET /v1/nodes`에서 배정 대상의 `lastHeartbeatAt`이 이번 기동과 DB 복귀 뒤의 시각으로 갱신되고 `status=active`, `labels.availabilityReason=ready`인지 확인한다. 이전 신호나 화면 배지만으로 판단하지 않는다.
3. `docker inspect --format '{{.State.Status}} {{.RestartCount}}' saintvision-worker`를 반복 확인한다. running이 유지되고 재시작 횟수가 늘지 않아야 한다. `docker top saintvision-worker -eo pid,nlwp,comm`의 전체 스레드 수는 설정에서 계산한 값과 대조하는 간접 신호다. 기본은 주 스레드 1개, 실행 2개, 제어 5개로 총 8개이며 갱신과 빌드를 켜면 각각 1개씩 늘어난다. 실행·제어 설정에 따라 합계도 달라진다. 총수만으로 각 일꾼의 동작을 확인할 수 없다. `started=$(docker inspect --format "{{.State.StartedAt}}" saintvision-worker) && docker logs --since "$started" saintvision-worker`로 이번 시작 시각 이후의 시작 오류를 따로 확인한다. 실제 작업 전달과 정상 종료 영수증은 승인된 점검 작업으로만 확인한다. DB 준비가 늦으면 DB 접속 성공 뒤에도 worker가 준비되기까지 약 1분 더 걸릴 수 있다.
4. `systemctl list-timers --all sv-alarm-check.timer`와 `sudo journalctl -b -u sv-alarm-check.service --no-pager`에서 DB 복귀 뒤의 새 평가 시각과 정상 종료를 확인한다. 미확인·평가 불가·발생 경보는 정상으로 처리하지 않는다. 일상 점검 항목은 별도로 확인한다. 업로드를 사용하는 경우 쓰기 권한 확인과 유지 타이머의 다음 성공 및 3분 미만의 정리 기록도 확인한다.

관문이 준비되지 않으면 부팅 이후의 관문 로그와 재시작 횟수를 먼저 보존한다.

- 같은 호스트의 다른 주소가 443을 점유해도 모든 주소에서 수신하려는 Nginx는 시작하지 못하며 `127.0.0.1:443`에서 연결 거부나 TLS 오류가 나타날 수 있다. `sudo ss -H -lntp 'sport = :443'`로 443을 듣는 모든 주소와 소유 프로그램을 확인한다. 임의로 프로그램을 끄거나 기존 API 설정을 바꾸지 말고 보고한다. 승인된 방법으로 충돌을 해소한 뒤 인증서와 API·포털 두 가상 호스트를 다시 검증한다.
- 숫자 주소에서 502가 나오면 control-plane의 준비 상태와 연결 경로를 확인한다. 이름 방식에서 `host not found in upstream`과 반복 종료가 보이면 관문과 같은 네트워크에서 이름 해석과 서버 접속이 돌아오는지 확인한다.
- 설정 파일이 없을 때는 Nginx가 실행 중이어도 443을 듣지 않을 수 있다. 파일을 뒤늦게 놓아도 자동으로 읽지 않으므로 승인본과 마운트를 대조하고 변경 승인 후 구문 검사와 reload를 거쳐 443을 재검증한다.
- 인증서나 키를 읽지 못하면 기동이 반복 실패할 수 있다. 파일 경로·권한·유효 기간·인증서와 키의 일치를 확인하고 승인된 복구 후 443과 인증서 지문을 다시 검증한다. 자동 복귀를 전제하지 않는다.

마감까지 하나라도 확인되지 않으면 배정을 열거나 재시작을 반복하지 않는다. 부팅과 DB 복귀 시각, 마지막 신호 시각, 컨테이너 상태와 재시작 횟수, 타이머 결과, 실패 단계를 비밀값 없이 기록해 담당자에게 보고한다.

GitHub 일회용 예행에서 Docker를 재시작하고 의존 서비스의 기동을 지연했다. DB 접속 뒤 worker 스레드 확인까지 약 47초가 걸린 사례가 있다. 이 관측값은 복귀 보장 시간이 아니다. 시험은 컨테이너 관문과 로컬 MinIO의 빈 업로드 대기열을 사용했다. 실제 호스트 부팅, 전원 차단 뒤 복귀, 원격 업로드는 미검증이다.

## PC5 24시간 관측 예약 작업

PC5의 관리자 PowerShell에서 승인된 배포본을 사용한다. `$PythonExe`는 관리자가 설치하고 일반 사용자는 바꿀 수 없는 64비트 Python 3.14 실행 파일의 전체 경로다. `$CandidateSha`는 소유자가 승인한 관측 대상의 소문자 40자리 Git SHA다. 관측 대상의 실제 배포 일치는 시작 전에 별도로 확인한다. 단계별로 성공을 확인한 뒤 다음 단계로 간다.

1. 다음 명령은 `SaintVisionObserver`를 제한된 Local Service 계정으로 등록한다. 로그인 세션이나 콘솔을 유지할 필요가 없다. 이미 있는 작업이나 같은 이름의 서비스는 덮어쓰지 않는다. 등록 자체로는 관측하지 않는다.

```powershell
& .\deploy\release\pc5-observer.ps1 Register -Python $PythonExe
```

2. `$env:ProgramData\SaintVisionObserver`에 사전등록과 일치하는 `targets.json`과 `reader.json`을 UTF-8(BOM 없음)으로 새로 작성한다. 형식은 `tools/external_monotonic_observer.targets.example.json`과 관측기의 `run --help`를 따른다. 실제 값은 저장소에 넣지 않는다. CA 파일은 절대 경로로 지정한다. 단일 프로젝트의 노드 조회만 가능한 계정의 비밀값은 Local Service 프로필 아래 별도 비공개 파일로 지급하고 `clientSecretFile`에는 그 절대 경로만 넣는다. 관리자, SYSTEM과 Local Service만 읽을 수 있는지 확인한다. 이 계정은 같은 PC의 다른 Local Service 프로세스와 공유되므로 해당 프로세스도 신뢰할 수 있는 전용 환경에서만 사용한다. 입력과 프로그램은 Local Service에 읽기만 허용하고 `windows` 아래에만 결과를 쓴다.

3. 소유자의 시작 승인을 받은 뒤 다음 명령을 한 번 실행한다. 자기 호스트 한 대의 별도 승인까지 받은 경우에만 `-ApprovedSelfAlias`에 해당 별칭을 준다. 전원과 배터리의 자동 절전·최대 절전 타이머 중 하나라도 켜져 있거나 확인하지 못하면 시작을 거절한다. 설정은 변경하지 않는다. 덮개 닫기, 수동 절전, 조직 정책과 전원 공급은 운영자가 별도로 확인한다.

```powershell
& .\deploy\release\pc5-observer.ps1 Start -Candidate $CandidateSha -ApproveStart
```

4. 관측 중에는 PC5를 종료하지 않는다. Windows 빠른 시작이 켜져 있으면 종료 후 다시 켜도 재부팅으로 인식되지 않을 수 있다. 재부팅이 필요하면 **다시 시작**을 선택하고, 중단된 관측은 새 승인으로 처음부터 진행한다.

   아래 명령으로 `active`와 후보, 창 번호를 확인한다. 이미 실행 중이면 추가 시작을 거절한다. Start는 해당 창 전용 휘발성 레지스트리 키에 임의 값을 기록한다. 작업은 요청과 키가 일치할 때만 시작한다. 재부팅이나 키 삭제로 값이 없어지거나 달라지면, 아직 표본이 없는 시작 요청도 실행하지 않는다. 예약 작업의 부팅 트리거는 이전 창을 `InterruptedByReboot`로 기록한다. 이어 붙이지 않고, 새 승인으로 다른 창을 시작한다. 작업이 멈췄는데 `Pending` 또는 `Running`이 남으면 원인을 조사하고 Stop으로 정리한다.

```powershell
& .\deploy\release\pc5-observer.ps1 Status
```

`windows\<창 번호>` 아래의 `request.json`, 원본 samples, 10분마다 기록하는 `progress.jsonl`, 요약과 `status.json`을 함께 보존한다. 종료 시 기존 관측기가 원본으로 재검증한다. 예상·기록·제때 검증된 구간이 각각 144개이고 기존 판정도 성공해야 `Passed`다. `Failed`, `Incomplete`, `Refused` 및 중단 상태는 통과로 세지 않는다. 시계가 느려 구간이 145개가 되어도 Incomplete로 처리한다. 거절 사유는 status.json의 고정 문구로만 확인한다. 전송과 카드 기록은 자동화하지 않는다. GitHub의 단축 시험과 모의 재부팅은 24시간 증거에서 제외한다.

5. 필요할 때만 다음 명령으로 중단한다. 중단한 창은 재개하지 않는다.

```powershell
& .\deploy\release\pc5-observer.ps1 Stop
```

6. 종료 확인 뒤 예약 작업만 제거한다. 원본과 설정은 남는다. 폐기 시에는 별도로 계정 자격을 회수하고 비공개 파일을 보관 정책에 따라 처리한다.

```powershell
& .\deploy\release\pc5-observer.ps1 Remove
```

## PC5 읽기 전용 preflight와 로그인 14판 CRL

```powershell
powershell -File deploy/release/pc5-preflight.ps1 -MinFreeMiB 3328
```

가용 메모리, IdP·IdP gateway 서비스와 실행 중인 외부 관측 예약 작업 및 표본 파일, TCP 80/443/9443 listener, 로그인 14판의 root/issuing CRL과 CRL bundle HTTP 상태를 JSON으로 보고한다. 서비스 미설치도 예외 없이 `Missing`과 `ready=false`로 보고한다. 서비스·방화벽·파일을 바꾸지 않는다.

TCP 80은 `Caddyfile.crl`의 `/crl/sv-https-root-g2.crl`, `/crl/sv-https-issuing-g2.crl`, `/crl/sv-https-crls-g2.pem` 경로다. HTTP 가용성만으로 폐기 검증을 대신하지 않는다. 로그인 14판 소유자는 승인된 `crls.py verify` 절차와 PC2 백업 CDP 대조를 별도로 실행하고, 실제 listener와 인증서 체인 파일을 release manifest와 대조해야 한다.

## 관문 적용과 두 복귀 경로

- `nginx/nginx.conf`, `default-gateway.conf.template`, `portal-gateway.conf.template`이 실제 배포 파일이다. `log_format privacy`는 query와 Referer를 남기지 않고 `/v1/`만 `gateway_access` JSON을 남긴다.
- portal은 TLS 1.2/1.3, HSTS, hostname별 CSP를 사용한다. `/assets`와 `/auth-config.js`에도 보안 헤더를 반복해 Nginx `add_header` 상속 덮어쓰기를 방지한다.
- HTTPS upstream은 `proxy_ssl_verify on`과 CA bundle을 사용한다. SSE는 24h, terminal WebSocket은 3600s이며 `/v1/`에 `traceparent`를 전달한다.
- `tools/role_gateway_apply.py apply`는 candidate와 CP·Node mTLS digest를 검사하고 실패 시 portal만 원복한다. 성공 후에는 같은 backup으로 `tools/role_gateway_apply.py rollback`을 실행해 화면만 되돌린다. 자산은 복사 완료 후 directory swap으로 교체한다.
- 이전 설정 볼륨을 지정한 previous.env에서 `INV_RELEASE_ROLLBACK_MANIFEST`를 설정하고 `pc3-services.sh preflight`, `pc3-services.sh rollback` 순서로 실행한다. 기본값은 다섯 서비스다. 관찰 서비스가 없던 종전 네 서비스 판으로 복귀할 때만 이전 manifest와 함께 두 명령 모두 `INV_RELEASE_LEGACY_FOUR=1`을 지정한다. 이때 관찰 볼륨과 인증서 검사를 건너뛰고 관찰 중지 경고를 출력한다. 되돌리기는 observer를 중지하며, 정상 관측을 확인하기 전에는 배정을 열지 않는다. 복귀 후 두 변수를 해제한다. 관찰 서비스 포함 다섯 개(종전 배포는 네 개) 서비스의 이전 이미지 ID가 로컬에 있고 저장소 서버 ID가 현재와 같아야 한다. 임시 Compose 파일로 ID를 직접 지정하고 기동 후 해당 컨테이너의 실제 ID를 대조한다. 태그는 바뀌지 않으므로 이후 일반 up은 다시 현재 태그를 사용한다. 대조 실패 시 배정 개방을 중단한다. pull·build·migration·DB 복원은 하지 않는다.
- DB 새 쓰기 이후에는 image 복귀와 DB 복원을 분리한다. DB 복원은 별도 승인과 복구 절차 없이는 실행하지 않는다.

## 실행 중 release 식별

후보의 깨끗한 체크아웃에서 승인 SHA를 대조한 뒤 세 제품 이미지를 만든다. 후보 기동 전에 다음 명령으로 각 이미지의 revision을 확인한다. 빌드 후 기동은 별도 승인 절차로 진행한다.

```bash
bash -euo pipefail -c '
  test -z "$(git status --porcelain)"
  export INV_RELEASE_SOURCE_SHA="$(git rev-parse HEAD)"
  test "$INV_RELEASE_SOURCE_SHA" = "${INV_RELEASE_APPROVED_SHA:?}"
  docker compose --project-name "${INV_RELEASE_COMPOSE_PROJECT:?}" -f docker-compose.prod.yml build control-plane worker observer
  for service in control-plane worker observer; do
    test "$(docker image inspect --format "{{index .Config.Labels \"org.opencontainers.image.revision\"}}" "$INV_RELEASE_COMPOSE_PROJECT-$service")" = "$INV_RELEASE_SOURCE_SHA"
  done
'
```

이전 판과 후보의 명세에서 외부 이미지 표시는 `minio` 서비스의 `saintvision-minio` 컨테이너에만 허용한다. `"external": true`와 `"repoDigest": "저장소@sha256:64자리"`를 함께 넣고 승인된 `INV_MINIO_IMAGE`를 사용한다. 명세의 `imageId`가 실행 이미지 ID와 일치해야 한다. 같은 이미지가 여러 저장소에 배포되면 로컬 `RepoDigests`가 여러 개일 수 있어 그중 하나가 승인한 저장소와 digest 모두에 일치하면 된다. Docker Hub의 생략된 `docker.io/`만 동일하게 취급한다. 이 경우에만 공급자 revision과 제품 SHA 대조를 생략한다.

후보는 `status=VERIFIED`와 **`configuration=candidate-five`**를 모두 확인한다. postgres, minio, control-plane, worker, observer가 모두 있어야 하고 세 제품 서비스의 revision이 승인 SHA와 일치해야 한다. observer가 없는 이전 네 서비스는 `--expect legacy-four`를 명시할 때만 판정한다. 기본값은 `candidate-five`다. 모든 컨테이너 이름은 `saintvision-<서비스>`여야 한다. 이전 이미지에 revision이 없으면 `REVISION_UNVERIFIED_IMAGE_ID_ONLY`로 표시하며 이미지 ID를 대조한다. 다른 revision이나 불완전한 목록은 거절한다.

`tools/role_release_manifest.py inspect --expect candidate-five --manifest <manifest>`는 container ID·Compose project·image ID·config file SHA-256과 DB의 `public.alembic_version`, `inv.control_epoch`를 읽기 전용으로 대조한다. DB 접속은 `INV_RELEASE_INSPECTION_DSN`으로 받고 읽기 전용 트랜잭션을 사용한다. container environment, DSN, 토큰, 비밀 파일 내용은 출력하지 않는다.

## 합성 검증

`role-release-smoke.yml`은 실제 Compose 렌더링, disposable PostgreSQL, HTTPS uvicorn upstream, 실제 Nginx 설정·포털 파일, RS256 서명 토큰, live gateway apply/rollback, 실제 `docker inspect`와 DB revision/epoch 대조를 실행한다. direct SQL heartbeat는 시험 fixture로만 `databaseHeartbeatFixturePersisted`에 표시하고 인증된 Node heartbeat로 승격하지 않는다. 결과는 항상 합성 `UNMEASURED`이며 운영 인수가 아니다.

### 기존 PC3 HTTPS 관문 확인

기존 Nginx의 관리 주체를 운영 기록에서 확인한 뒤 PC3에서 아래 명령을 실행한다. 이 명령은 관문을 설치하거나 시작하지 않는다. 관리자가 불명확하거나 검사에 실패하면 적용하지 않는다. Nginx가 아닌 관문은 지원하지 않는다. 이 경우 작업을 멈추고 해당 관문을 위한 별도 절차를 승인받는다. `LIVE`는 기존 `cp-gateway.conf`와 포털을 둘 영구 디렉터리의 절대 실경로다.

**443 단계에서 실제 파일을 읽기 전용으로 대조한다.** 기존 `cp-gateway.conf`의 연결 대상과 준비 확인 경로를 확인하고 기존 API 가상 호스트는 변경하지 않는다. 포털은 적용 전 후보와 적용 후 `$LIVE/portal-gateway.conf`의 모든 `proxy_pass`를 확인한다. 호스트의 `127.0.0.1:8080`에 직접 닿는 PC3 관문은 `@UPSTREAM_HOST@`를 `127.0.0.1`로 치환하고 `http`와 포트 `8080`을 쓴다. 별도 컨테이너 네트워크에서 루프백은 관문 자신을 가리킨다. 이때는 관문에서 해석되고 접속 가능한 승인된 서버 이름과 포트를 사용한다. 호스트 루프백에만 공개된 포트는 이름만 바꿔서는 연결되지 않는다. 승인된 경로가 없거나 실제 값이 다르면 적용을 중단한다. `INV_GATEWAY_IPV4`는 관문의 수신 주소다. `inspect`와 `verify`는 포털의 upstream이 표준값과 다른지 알려 주지 않는다.

지원하는 IPv4 수신 주소는 전체 인터페이스(`0.0.0.0`), 루프백(`127.0.0.1`), 이 호스트의 활성 LAN 주소다. LAN 주소 하나에서만 443을 받으면 아래 명령 전에 `export INV_GATEWAY_IPV4="${PC3_LAN_IPV4:?}"`로 그 주소를 지정하고 모든 검사와 적용에서 유지한다. 기본 연결 주소는 `127.0.0.1`이다. IPv6 전용 수신은 지원하지 않는다.

```bash
export INV_GATEWAY_MANAGER="container:${EXISTING_GATEWAY:?}"
# systemd가 관리하는 경우에는 위 한 줄 대신 다음 줄을 사용한다.
# export INV_GATEWAY_MANAGER=systemd:nginx.service
python tools/role_gateway_apply.py inspect --live "${LIVE:?}"
```

- Linux에서 기본 설정으로 실행 중인 Nginx의 마스터 프로세스와 IPv4 수신 소켓을 확인한다. Docker 서비스는 부팅 등록과 실행 상태, 기존 컨테이너는 `always` 또는 `unless-stopped`가 필요하다. 수동으로 중지한 `unless-stopped` 컨테이너는 자동 복귀를 기대할 수 없다. 호스트 네트워크 또는 호스트 443을 게시한 컨테이너만 지원한다.
- 컨테이너의 `/etc/nginx/conf.d`와 `/usr/share/nginx`는 같은 LIVE에, `/etc/nginx/nginx.conf`와 `/etc/nginx/certs`도 지속되는 호스트 경로에 바인드해야 한다. systemd의 경우 부팅 등록된 활성 `nginx.service`와 기본 설정 파일, LIVE를 가리키는 설정 디렉터리, LIVE 아래의 웹 자산으로 연결되는 루트를 확인한다. 검사 대상 파일 시스템은 ext3, ext4, xfs, btrfs, zfs다. 임시 경로, 임의 설정 경로, 중첩 마운트 등 확인할 수 없는 구성에서는 중단한다.
- 첫 적용은 `portal-gateway.conf`와 `portal-assets`가 모두 없고 기존 API와 영구 연결 위치가 확인될 때만 진행한다. 포털 파일 일부만 남았으면 중단한다. `inspect`의 `portalPresent`가 false일 때 아래 `verify-api`로 기존 API를 확인한다. 첫 백업의 숨김 파일 `.portal-absent.json`과 기존 기본 설정 파일이 있다면 함께 보존한다.
- 기존 승인 절차의 `apply`도 백업 생성 전에 이 검사를 반복한다. 적용 직후와 계획된 재시작 뒤에 각각 아래 명령으로 `VERIFIED`를 확인한다. 두 주소 모두 로컬 443에 SNI로 연결하므로 외부 기기에서의 DNS와 통신은 별도로 확인한다. CA와 두 단일 PEM 서버 인증서는 별도 승인본을 사용한다. 검증 실패 시 배정을 열지 않는다.

```bash
python tools/role_gateway_apply.py verify --live "${LIVE:?}" \
  --ca "${APPROVED_CA:?}" --portal-cert "${APPROVED_PORTAL_CERT:?}" \
  --api-cert "${APPROVED_API_CERT:?}"
```

`portal.sv.lan`의 첫 페이지와 인증 설정을 LIVE 파일과 바이트별로 대조한다. `cp.sv.lan/readyz`의 응답은 HTTP 200이며 `status=ready`, `scope=authenticated-control-api`여야 한다. 두 주소 모두 신뢰 경로, 호스트 이름, 유효 기간과 서버 인증서 일치를 확인한다.

`verify`가 실패하면 배정을 닫은 채 해당 적용의 **같은 백업**과 승인된 명령으로 `rollback`을 실행한다. 두 명령 변수에는 적용 때 승인한 재적용 명령과 신호 확인 명령을 그대로 넣는다.

```bash
python tools/role_gateway_apply.py rollback \
  --live "${LIVE:?}" --backup "${BACKUP:?}" \
  --rollback "${ROLLBACK_COMMAND:?}" --heartbeat "${HEARTBEAT_COMMAND:?}" \
  --source-sha "${INV_RELEASE_SOURCE_SHA:?}" --approved-sha "${INV_RELEASE_APPROVED_SHA:?}" --execute
```

결과가 `ROLLED_BACK`인지 확인한다. 기존 포털이 있었으면 이전 인증서로 위 `verify`를 다시 실행한다. 첫 적용을 되돌렸으면 포털 파일이 다시 없어졌는지 확인하고 다음 명령으로 API만 검사한다. 복귀나 재검사에 실패하면 작업을 중단하고 보고한다.

```bash
python tools/role_gateway_apply.py verify-api --live "${LIVE:?}" \
  --ca "${APPROVED_CA:?}" --api-cert "${APPROVED_API_CERT:?}"
```

GitHub 일회용 Linux에서 확인한 자동 복귀 범위는 **Docker 서비스 재시작**이다. PC 재부팅과 정전 후 복귀, systemd가 직접 관리하는 Nginx의 자동 복귀는 시험하지 않았다. 현장에서 재시작 후 같은 검사에 성공하기 전에는 배정을 열지 않는다.
