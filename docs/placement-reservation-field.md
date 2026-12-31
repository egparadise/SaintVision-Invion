# AC-11 배치 예약 측정

S05 자원 배치 37행의 예약만 측정한다. 실행 승인 두 건, enqueue, 실행 부하, 별도 취소 부하와 증거 수집 부하는 수행하지 않는다. 준비 API가 승인 요청을 만들며 취소 후 이력은 남는다. 기존 전체 시험 경로와 분리된다. 실제 운영 승인 전에는 아래 실행 명령을 사용하지 않는다.

## 사전 준비

제품에 model-runs/prepare와 배치 이벤트 원본 저장이 함께 배포돼야 한다. 깨끗한 후보 checkout에서 실행한다. 제어 서버의 운영자 계정으로 저장소 밖 비공개 디렉터리에서만 입력과 출력을 관리한다. Git이나 CI, 공유 로그에 원본을 넣지 않는다.

- 기존 five-node-release-load-manifest:1에 placement 객체를 추가한 뒤 서명한다. placement는 origin, tenantId, projectId, deviceNodes(장비 ID에서 nodeId로 매핑), images(배포 역할별 이미지 SHA-256에서 접두어 제거), model을 담는다. model은 modelId, modelVersion, workload로 구성한다. 검증된 로컬 합성 모델 복제본을 작업자 네 대에 준비한다. WorkloadSpec에 targetNodeId를 생략하고 resources는 cpuMillis 100, memoryBytes 134217728, gpuCount와 minVramBytes 0으로 둔다. inventoryRevision은 inventory.json의 revision에서 sha256: 접두어만 뺀다. 작업자 순서는 devices 배열의 독립 Ubuntu 작업자 순서다.
- 등록 다섯 대 중 PC3은 제어면과 DB를 공유하므로 ADR-100에 따라 후보에서 제외한다. 실행기는 nodeIds 네 개를 보낸다. 실제 후보가 다르면 중단한다. 작업자별 maxTestRuns와 기존 디스크 및 WAL 하한은 승인 문서를 따른다.
- 기존 실행 승인 파일과 별개로 같은 신뢰 공개키로 검증할 five-node-live-load-approval:1 형식의 http-approval.json, 정식 accessToken과 expiresAt을 담은 token.json, five_node_lab_preflight용 inventory.json, role_release_manifest용 release.json을 준비한다. INV_RELEASE_INSPECTION_DSN과 INV_PLACEMENT_READ_DSN은 해당 배포의 운영자 읽기 연결이다. 후자는 노드와 작업, 백업, outbox 및 idempotency를 읽을 수 있어야 한다. DB 변경은 하지 않는다.
- 관측 담당자는 health.json에 기존 _health의 devices, inventoryRevision, quiet24h, 서비스별 건강 불리언과 runId, observedAt, validUntil을 기록한다. observedAt은 수집 시작 시각으로 둔다. pitr는 그 수집 중 실행한 pitr_archive.py status의 원본 객체다. missingAfterBackup이 0이고 newestBackup과 일치하는 검증된 보존 기간 내 기준 백업이 있어야 한다. 백업 완료 시각과 경과 시간을 남긴다. 별도 나이 제한은 정해지지 않았다. 서비스 건강을 직접 확인할 수 없으면 진행하지 않는다.
- PC5에서 python -m tools.pc5_load_memory --run-id <runId> --output <pc5.json> --valid-seconds <운영자가 지정한 관측 유효기간> 으로 계속 측정한다. 비공개 경로에 두 관측 파일을 원자적으로 갱신한다. 유효기간은 시험 제한 시간이 아니다. 유효기간을 알 수 없으면 시작하지 않는다.

## 명령

기본 계획은 python -m tools.run_five_node_release_load --manifest <manifest> --output <summary> 이다.

별도 현장 승인과 확인을 받은 경우에만 다음을 사용한다.

```sh
python -m tools.run_five_node_release_load --manifest <manifest> --output <summary> --placement-field <private> --execute --approval-file <approval> --approval-public-key <pub> --journal <new-dir> --confirm-run <runId>
```

새 디렉터리와 새 runId만 사용한다. 예약은 서명된 windows.evidence 시작 이상, 종료 미만에만 허용한다. 도중 만료되면 측정을 중단하며 취소와 회수 확인은 계속한다. 중지 신호가 오면 새 예약을 중단하고 응답을 기다려 취소한 뒤 자원 합계와 미종료 작업을 검사한다. 프로세스 강제 종료나 미확인 잔여가 있으면 같은 명령에 --recover-only를 추가한다. 유효한 승인이 필요하다. 마지막 묶음의 키로만 조회하고 취소한다. 의도 파일을 편집하지 않는다. 미확인 키는 운영자가 원장을 대조한다. 복구는 측정 성공이 아니다.

각 묶음의 intent.json은 요청 전 기록이고 request-*.json은 개별 응답 시각과 오류를 담는다. measurements.json에 재현 입력과 중단 및 잔여 목록을 보존한다. 20·35·50건 각 3회 모두 끝나고 종료 코드 0과 COLLECTED가 확인된 경우에만 마지막 50건의 placement-axis.json 전체를 AC-11 비공개 입력의 physical-five-node-ac05-placement-load에 넣는다. 이 도구는 합격을 선언하지 않는다. 판정기는 같은 커밋에서 배치를 다시 계산한다.
