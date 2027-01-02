# AC-12 현장 기록과 사용자 인수

검증 중인 도구다. 검토가 끝난 도구와 pins.json, 같은 판의 깨끗한 소스, 해당 판의 의존성을 설치한 Python을 사용한다. lab 폴더는 배포하지 않는다. 실제 인수는 사용자만 한다.

## 선언서

설치 운영자가 실제 배포의 images.json, plan.json, proof 하위의 원본 다섯 파일을 준비한다. 파일명은 journey, targets, recovery, web, verdict다. 담당자는 판정 번호와 각 자료의 출처·내용·판정 및 같은 커밋인지 직접 대조한다. 파일 해시 일치는 자료의 합격을 보장하지 않는다. plan의 source는 전체 커밋, images는 images.json 원문 객체, tenant와 author는 현장 테넌트와 작성자, version은 그 테넌트의 새 판본, verdict는 판정 번호다. proof는 파일명별 SHA-256, limitations는 남은 제한의 문장 목록이다. records 각 항목은 project, run, evidence, receiptSha256, evidenceSha256이다. 원본 실행과 결과 확정, 정지 영수증, 출력 해시 및 업무 연결을 모두 대조한다. 실제 완료된 실행에서 옮긴 기록이며 원본 실측이 더 생기지 않는다.

전용 세션에서 기존 설치 계정 연결을 AC12_INSTALL_DSN으로 주입한다. 비밀을 명령줄이나 안내 파일에 적지 않는다. 기존 검사 계정의 INV_RELEASE_INSPECTION_DSN도 같은 DB를 가리켜야 한다. 실제 배포 호스트에서 python register.py ROOT plan.json > bundle.json 을 시작한다. 도구가 실측 시작을 알린 뒤에만 새 전용 실행을 만든다. 결과가 확정되면 원본 식별값과 해시를 plan.json에 넣고 측정종료를 입력한다. 실행마다 판본이 기록되는 것은 아니다. 양끝에서 배포와 컨테이너 및 기동 시각이 같았음을 관측하며 구간 밖의 실행은 제외한다. 14일이 지나거나 구간 중 재기동한 경우 새 실측이 필요하다. 미리 보기를 읽고 적용할 때만 확인해시를 직접 입력한다. 같은 입력을 재점검할 때는 --existing bundle.json 으로 읽기만 수행한다. 이때 기존 파일과 출력 파일을 분리한다. 적용 뒤 설치 연결을 세션에서 제거한다.

## 인수 시간에만 열기

관리자가 PC5에서 인증을 마친 공식 관리 CLI를 사용한다. 동시 편집을 중지하고 이전 주소 목록을 별도로 보관한다. python callback.py check-off --realm REALM --kcadm /absolute/path/kcadm.sh 로 설치를 확인한다. http://localhost:3005/* 등 별표가 있으면 중단한다. 같은 명령의 check-off를 add, check-on 순서로 바꿔 실행한다. sv-portal에 http://127.0.0.1:3005/callback 하나만 임시로 더한다.

통합 서버에서 INV_RELEASE_ACCEPTANCE_WRITE_ENABLED=true로 프로세스를 다시 만든다. 모든 판의 인수 제안, 조건부·거절 결정, 제안 목록·상세, 확인 및 철회가 함께 열린다. 근거 조회는 별도다. 인수자마다 전용 PC에서 site.json에 api와 issuer의 HTTPS 주소, tenant를 넣고 신뢰할 CA를 site-ca.pem에 둔다. --status 및 --status --collect는 배포 호스트에서만 쓴다. 이 호스트에도 site.json의 tenant가 필요하다. INV_READINESS_DSN은 이 호스트의 운영 판정 읽기용이다. 각자 releases.accept와 300초 이내의 새 다중 인증이 필요하다.

## 사람의 결정과 종료 확인

python decide.py ROOT bundle.json --interactive-only 를 각자 실행하고 브라우저에서 본인 계정으로 직접 로그인한다. 토큰을 복사하거나 전달하지 않는다. 공유 계정을 쓰지 않는다. 사용자가 커밋, 이미지, 판정 번호, 근거와 남은 제한을 직접 확인한다. 선택에 기본값이 없다.

- 조건부는 실제 조건을 적은 한 사람의 결정이다. 운영 승인은 거짓으로 남는다.
- 최종은 잔여 제한을 읽고 추가 조건 없이 인수하겠다는 제안이다. 다른 사람이 독립적으로 로그인해 확인을 선택하고 제안 번호와 내용을 대조한다. 최종 승인에는 서로 다른 두 명이 필요하다.
- 기존 결정을 변경할 때는 권한자가 사실에 맞는 사유로 직접 철회해야 한다. 조건이 모두 해소됐는지를 자동으로 확인하는 절차는 없다. 이행 자료와 잔여 제한을 두 사람이 직접 검토한다. 수집기 항목을 채우려고 조건이나 철회 이력을 만들지 않는다.

결과가 불분명하면 쓰기를 반복하지 않는다. python decide.py ROOT bundle.json --status 로 운영 판정을 다시 읽는다. 제품 화면에는 인수 상태가 없다. 수집기의 배포 세 항목과 operatorSignOff는 독립된 결과다. 조건부만으로는 운영 승인을 받지 못한다. 이전 제한 기록 없이 최초 결정이 최종이면 수집기의 제한 항목은 NOT_OBSERVED로 남는다. 사람의 인수만으로 현장 실측이 채워지지 않는다.

오류가 나도 쓰기 설정을 제거하고 통합 서버를 다시 만든다. 임시 주소를 지우기 전에 인수자 전용 PC에서 python decide.py ROOT bundle.json --check-off 로 새 로그인 후 대기 목록 차단 응답을 대조한다. 서버 설정에서 변수가 빠진 것도 따로 확인한다. 관리자는 callback.py remove 후 check-off 로 원복하고 주소 목록을 이전 기록과 대조한다. 임시 주소가 남거나 검증이 불가능하면 완료로 기록하지 않는다.

## 최종 확인

쓰기 설정 및 주소를 닫은 뒤 배포 호스트에서 python decide.py ROOT bundle.json --status --collect DIR --browser-run RUN 을 실행한다. DIR 아래에 images.json, proof/web, on-site, archive, backups를 둔다. 현장 자료 이외의 시험 입력을 쓰지 않는다. 환경에는 INV_S12_EXECUTOR, INV_PITR_DSN, INV_READINESS_DSN을 설정한다. 웹 원본에 판본이 없으면 gh로 첫 시도 실행의 워크플로, 전체 커밋, 성공 여부, 압축 파일 및 원문을 다시 확인해야 한다. 만료되었거나 확인되지 않은 원본을 임의의 판본과 연결하지 않는다.

인수 쓰기 설정을 끄며 같은 배포로 정상 재생성한 경우는 판정할 수 있다. 현재 커밋, 이미지, 등록부와 DB의 제어 epoch 및 마이그레이션 판을 다시 대조한다. 물리 DB 서버를 식별하지는 않는다. 실측 자료가 없을 때 일반 판정은 거짓이다. 원래 수집기의 전체 PASS와 같은 선언서의 실측 운영 승인 참을 모두 확인한다. 부분 통과, 누락, 읽기 실패는 완료가 아니다. 수집기 주장의 범위를 바꾸지 않는다.

이번 판은 NB-73에 실제 limitations 한 줄 이상이 필요하다. 조건부 인수(NB-75)와 그 철회(NB-76)가 없으면 최종 제안과 확인을 진행하지 않는다. 사실에 맞지 않으면 중단하고 인수 책임자에게 알린다.
PC3의 기존 읽기 전용 환경에서 python decide.py ROOT bundle.json --sequence 로 같은 조직·선언서의 조건부 기록과 철회를 조회한다. 출력은 AC12, 선언서 해시, 조건부 결정 번호, 확인 시각(UTC 초)이다. 두 사람이 각각 제안과 확인 전에 5분 이내의 문구를 직접 받아 입력한다. 만료되면 조회만 반복한다. 서버 상세에서 한계와 결정 번호를 다시 확인한다. 문구는 순서 실수 방지용이며 서명이나 보안 증거가 아니다. NB-80은 같은 조회를 반복한다.
ac12-*.json은 확인용이다. NB-80 통과 후 08-final-evidence-draft.md 2절 ④를 별도 새 폴더에 실행한다. 정식 판정에는 이 폴더의 s12-acceptance-*.json 한 건과 원자료만 쓴다. 이름을 바꾸지 않는다.
