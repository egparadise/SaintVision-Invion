# 장비 실행 준비와 정기 갱신

설치 운영자가 비공개 환경의 INV_PROVISION_DSN으로 실행한다. 앱과 커널 로그인은 사용할 수 없다. 데이터베이스 설치 관리자와 현재 제어 서버의 TLS 자료를 장비에 복사하지 않는다. 모든 명령은 먼저 --check로 전후 값과 blocked=false를 확인한다. 바꿀 때만 --check를 --apply --confirm <확인값> --reason <사유>로 바꾼다. 변경과 감사 기록은 한 거래다. 확인값이 달라지면 다시 조회한다. 사용 중에는 변경하지 않는다.

## 자원 및 실행 한도

등록된 현재 채널에서 장비가 응답할 때 실행한다. 실행 환경 설정에 쓸 고유한 res_ 번호를 미리 정한다. CPU 단위는 밀리코어, 메모리는 바이트다.

```sh
python tools/provision_node_execution.py --tenant "$TENANT" --node "$NODE" \
  --ca "$CA" --cert "$CP_CERT" --key "$CP_KEY" \
  --cpu-id "$CPU_ID" --cpu 1000 --memory-id "$MEMORY_ID" --memory 1073741824 --check
python tools/provision_node_execution.py --tenant "$TENANT" --node "$NODE" \
  --ca "$CA" --cert "$CP_CERT" --key "$CP_KEY" --limits "$LIMITS_COPY" --profile "$SERVER_PROFILE" --check
```

첫 명령은 실행 환경에 쓸 CPU와 메모리 두 행을 함께 만든다. 기존 행이 하나라도 있으면 고치지 않는다. 장비에서 관측한 총량까지만 등록할 수 있다. 실제 여유량과 예약 여부는 배정 때 별도로 판단한다.

두 번째 명령은 해당 장비의 실제 limits.json 사본을 쓴다. 장비가 제시한 protocols [1,2], 모든 실행 한도, 갱신 키와 상태가 일치하고 활성 키가 있어야 한다. protocol_max는 2, max_concurrent는 maxConcurrent로 기록된다. 조회와 적용 모두 새로운 mTLS 요청으로 확인한다. 기존 짧은 실행 전용 장비에는 이 작업을 하지 않는다.

서버 설정을 만들기 전에는 `SERVER_PROFILE`에 해당 장비에 배포할 서버 프로필 JSON의 경로를 지정한다. `INV_API_CONFIG`가 있으면 기본 장비와 `workspace.destinations`에서 해당 조직과 장비에 맞는 프로필을 확인한다. 이때 `--profile`은 생략할 수 있으며 둘 다 지정하면 일치해야 한다. 조회와 적용에 같은 설정을 사용한다.

`executionSize`에서 서버의 `max_cpu_millis`와 `max_memory_bytes`가 각각 장비의 `maxCpuMillisPerExecution`과 `maxMemoryBytesPerExecution` 이하인지 확인한다. 서버 항목을 빼면 기본값 1000 mCPU와 536870912바이트를 비교한다. `PROFILE_EXCEEDS_NODE`가 나오면 표시된 두 쌍의 값에 따라 서버 프로필을 낮추고 다시 점검한다. 장비의 한도를 올리지 않는다. Studio에서도 갱신형 실행을 준비할 때 선택한 장비에 요청 크기가 들어가는지 확인한다. 초과하면 승인 요청이 만들어지지 않는다.

## 고정 장비의 정기 갱신

첫 전환과 신규 장비의 첫 설치에는 쓰지 않는다. 신뢰할 수 있는 경로에 풀어 둔 검토 완료 정기 갱신 패키지, 제어 서버 상태 디렉터리, 직전 완료 묶음 원본이 필요하다. 모두 root 소유의 보호된 절대 경로를 쓴다. 전용 로그인은 inv_kernel을 상속하고 inv_renewal_worker에 SET만 가능해야 한다. 실행과 겹치는 시험에서는 실행 전에 범위를 미리 준비한다.

```sh
python tools/provision_renewal_scope.py --package "$PACKAGE" --state "$STATE" \
  --previous "$PREVIOUS_BUNDLE" --node "$NODE" --worker "$WORKER_LOGIN" --check
```

현재 저널이 prepared 또는 staging이고 아직 교체하지 않은 장비이면 install이다. 묶음 전체 전환 후 switched에서 다시 조회하면 finalize다. 직전 완료 서명과 서버의 마지막 완료 기록을 대조해 컨테이너와 기존 채널을 확인한다. 새 제안에서 대상 채널, 인증서, 단계별 정책을 읽는다. 별도 입력으로 덮어쓸 수 없다.

적용 때는 위의 공통 인자 외에 --receipt <전용 경로>가 필요하다. 장비와 단계마다 다른 파일을 쓴다. 영수증의 attempt, batch, publication을 node_renewal_control.py의 같은 이름 인자로 넘긴다. 화면이나 공용 로그에 파일을 출력하지 않는다. 응답이 끊기면 같은 단계에서 재조회한다. 같은 범위면 재적용으로 같은 영수증을 복구할 수 있다. 파일이 다르면 덮어쓰지 않는다. 기존 범위와 불일치하거나 단계가 이미 바뀌었으면 중단하고 기록을 대조한다. 이 등록만으로 기기를 정지하거나 갱신하지 않는다.
