# 프로젝트 파일 업로드 설치와 복구

0084를 적용한 뒤 DB 설치 운영자가 INV_PROVISION_DSN을 설정하고 아래 순서로 조직 한도를 정한다. 앱과 커널 계정에는 한도 변경 권한을 주지 않는다. 최초 기본값은 1 GiB와 동시 업로드 1건이다. 이후 생략한 값은 현재 설정을 유지한다.

```
python tools/provision_upload_limits.py --tenant <조직UUID> --check
python tools/provision_upload_limits.py --tenant <조직UUID> --max-bytes 1073741824 --max-active 2 --check
python tools/provision_upload_limits.py --tenant <조직UUID> --max-bytes 1073741824 --max-active 2 --apply --confirm <확인값> --reason "초기 업로드 용량 설정"
```

before, after, usedBytes, active를 대조하고 blocked가 false인 경우에만 같은 한도와 confirm으로 적용한다. 같은 설정이면 변경과 감사 기록이 추가되지 않는다. CHECK_AGAIN이면 다시 조회한다. 정리가 끝나지 않은 조각의 예약량도 포함한다. 프로젝트별 저장 용량과 노드 배정은 tools/provision_project_execution.py에서 별도로 확인한다. 파일 하나는 최대 1 GiB이며 조각은 최대 16 MiB다. 서버의 configurationReadiness.objectStore에는 실제 저장소 설정을 넣는다. 아래 두 정기 작업을 먼저 설치하고 확인한 뒤에만 서버 구성의 최상위 userUploads를 true로 설정한다. 기본값은 false다.

## 쓰기 권한 증거

저장소 관리자가 Linux에서 30초마다 python tools/attest_part_writer.py를 실행한다. 중복 실행을 막고 실행 실패를 경보로 보낸다. 관리자 작업에만 MINIO_ROOT_USER와 MINIO_ROOT_PASSWORD를 제공한다. INV_OBJECT_STORE_ENDPOINT, INV_OBJECT_STORE_BUCKET, INV_OBJECT_STORE_PREFIX, INV_OBJECT_STORE_ACCESS_KEY_ID는 제품의 실제 쓰기 대상과 일치시킨다. 관리자 작업과 서버 및 정리 작업은 같은 INV_PART_WRITER_PROOF 파일을 사용한다. 경로는 root 소유이며 그룹과 다른 사용자에게 쓰기가 금지된 디렉터리 아래의 절대 경로로 지정한다. 서버와 정리 작업에는 이 디렉터리를 읽기 전용으로 연결한다.

증거는 확인 시작부터 60초 미만만 유효하다. 확인 중에는 유효한 기존 파일을 유지하고, 성공한 뒤 원자적으로 교체하며 실패하면 삭제한다. 실행 52808773659에서 동일한 MinIO 이미지로 연속 5회 측정한 시간은 1.77~1.85초였다. 실제 호스트에서도 30초 이내인지 확인한다. 버전 관리 이력이나 다른 쓰기 주체가 있거나 증거가 누락되면 정리를 중지한다. 운영자가 수동으로 파일을 만들거나 시각을 갱신하지 않는다.

## 정리와 검증 재개

저장소 루트에서 서버와 같은 런타임 및 모듈 경로로 실행한다. INV_DATABASE_URL에는 테넌트 격리를 적용하는 런타임 접속을 사용한다. STORE_JSON은 configurationReadiness.objectStore 값만 담은 파일이다. 처음 한 번 실행한 뒤 활성 업로드가 없는 동안에도 테넌트마다 매분 실행한다.

```sh
python tools/maintain_user_uploads.py --tenant "$TENANT_ID" --epoch "$RECOVERY_EPOCH" --object-store "$STORE_JSON"
```

pending은 정리 대기, due는 닫힌 기록 중 재점검 기한 도래, verifying은 확인 중인 파일, errors는 이번 처리 오류 건수다. 하나라도 남으면 종료 코드 1이다. 다음 회차도 실행한다. 오류나 적체가 계속되면 저장소와 증거 갱신 기록을 확인한다. 정리 작업은 소유권을 검증한 뒤 삭제하고 뒤늦게 저장되는 객체도 재점검한다. 기록이나 객체를 직접 지우지 않는다.

서버가 시작할 때 현재 쓰기 증거나 동일 테넌트·저장소의 최근 3분 이내 정리 기록이 없으면 경고를 남긴다. 제어 서버와 /readyz는 계속 동작한다. 업로드 한도 조회와 새 업로드 시작은 503으로 거절하며, 증거와 기록이 복구되면 재기동 없이 다시 허용한다. 포털은 조각 PUT 경로에만 16 MiB를 허용하는 nginx 설정을 적용한다. 배포 후 정확히 16 MiB가 통과하고 1바이트 초과 시 413인지 점검한다.
