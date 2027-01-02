# PC3 정지 백업 및 격리 복원 7판

## 승인과 준비

백업 담당자는 작업 시간 동안 현장에 머무른다. 백업은 approval.json, 복원은 restore-approval.json에 각각 소유자가 승인한 구간과 서로 다른 암호문·키 매체를 지정한다. 두 양식은 빈 상태로 인계한다. PC3의 승인 창과 매체는 미확정이다.

백업 호스트에는 Linux, root 권한, Python 3.11 이상, systemd, tmux, Docker, GnuPG, flock, lsof, OpenSSL, curl 및 tar가 필요하다. site.json은 로컬 설정이다. 승인한 공개키의 지문과 유효 기간을 확인하고 같은 수신자·옵션으로 더미 자료를 암호화해야 정지 단계로 넘어간다.

## 백업 실행

일반 사용자 셸에서 첫 줄을 실행한다. 열린 root 셸에서 둘째 줄을 실행한 다음, root 소유 tmux 안에서 셋째 줄을 실행한다. /ABS는 승인된 절대 경로로 치환한다.

    sudo -i
    tmux new-session -s cold-backup
    unshare --mount --propagation private python3 -B /ABS/package/backup.py /ABS/approval.json

시작 전에는 타이머가 대기 중인지 검사한다. 복사 전후 컨테이너 상태·시각·재시작 횟수, 볼륨 쓰기 주체와 원본 트리의 inode·크기·수정 시각 등을 비교한다. 하나라도 바뀌면 완성본을 게시하지 않는다. 마운트 구성은 모든 필드를 비교하며 나열 순서는 무시한다.

## 서비스 복구와 수동 조치

기동 대상은 설치된 로컬 설정에 고정한다. 작업별 복구 기록과 공유 잠금은 백업 매체와 분리된 /run에 둔다. 별도 프로세스가 flock을 획득한 뒤 실제 상태를 다시 확인하고 기동한다. 잠금은 시도당 최대 3초 기다리며, 기동 실패는 1초 간격으로 다시 확인한다. 본체는 정지 절차 시작으로부터 300초, 타이머는 발동 후 115초를 복구 확인 구간으로 사용한다. 마지막 명령의 수행 시간은 구간 끝에 걸칠 수 있다. 두 번 연속 정상으로 확인돼야 복구 성공이다.

OOM 또는 종료 코드 137, 예상 밖 쓰기 컨테이너는 즉시 수동 확인이 필요하다. 타이머 실패는 systemd 저널과 가능한 경우 /run/offline-recovery-owner-alert에 남는다. 담당자는 tmux와 저널을 열어 둔다. 호스트 재부팅으로 /run과 일회성 타이머가 사라진 경우에도 다음 순서로 확인한다.

    cat /run/offline-recovery-owner-alert
    systemctl --failed
    journalctl -p crit --since today
    docker inspect -f '{{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}}' <고정_ID>
    docker ps --filter volume=<승인한_볼륨>
    docker start <고정_ID>

마지막 명령은 원인을 해소하고 다른 쓰기 주체가 없음을 확인한 뒤 실행한다. 발급자, 서명키와 준비 상태를 다시 확인한다. 마운트 해제만 실패하면 코드 16이며 선행 실패가 있으면 원래 종료 코드와 MOUNT_CLEANUP_REQUIRED를 함께 남긴다.

## 격리 복원

PC5 내부 디스크에 복호화 키를 두지 않는다. 소유자가 별도 오프라인 외장 매체를 연결하고 승인 기록과 대조한다. 키 홈은 전용 디렉터리로 권한 0700을 적용한다. 복원은 findmnt와 lsblk로 시스템·암호문 디스크와 다른 물리 장치인지, 이동식 또는 USB 장치인지 확인한다. 물리 장치를 식별할 수 없으면 거절한다.

    sudo python3 -B /ABS/package/supervisor.py --backup /ABS/completed-backup --distribution /ABS/keycloak --key-home /ABS/offline-key-home --approval /ABS/restore-approval.json

공개키만 있거나 비밀키 상태를 판별할 수 없으면 중단한다. 암호나 PIN은 GnuPG pinentry에 직접 입력한다. 암호 없는 비밀키 사용은 소유자의 별도 결정이 필요하다. 복원 결과는 realm별 개수와 보존된 기록의 시각이다. 실제 마지막 변경 시각은 미확인으로 남는다.

    sudo python3 -B /ABS/package/supervisor.py --cleanup

강제 종료 뒤에는 위 명령으로 이 작업이 만든 systemd 단위, 프로세스, tmpfs와 폴더의 정리를 확인한다. 새 복원 시작 전에도 같은 검사를 수행한다. 정상 종료 코드와 PLAINTEXT_REMOVAL_VERIFIED를 확인하고 키 매체를 회수한다.

## 7판 현장 통과 조건

담당자는 정지 전 PC3 내부 디스크에 프로그램과 site.json이 함께 있는지 확인한다. 아래 결과에서 실제 프로그램 경로와 루트의 물리 디스크를 확인하고, 외장 백업 매체나 네트워크·임시 마운트에 의존하면 진행을 중단한다. 복구 타이머는 이 경로의 프로그램을 다시 호출한다.

    realpath /ABS/package/watch.py /ABS/package/backup.py /ABS/package/site.json
    findmnt -T /ABS/package/watch.py -o SOURCE,FSTYPE,TARGET,MAJ:MIN
    findmnt -T /ABS/package/site.json -o SOURCE,FSTYPE,TARGET,MAJ:MIN
    findmnt -T / -o SOURCE,FSTYPE,TARGET,MAJ:MIN
    lsblk -o MAJ:MIN,PKNAME,TYPE,TRAN,RM,MOUNTPOINTS

승인할 매체와 키를 선정한 뒤, 실제 운영 자료 대신 짧은 합성 파일로 왕복 시험한다. PC3 백업 측에서는 공개키만 사용한다. 복호화는 격리 복원 장비에서 소유자가 외장 키 매체를 연결한 뒤 진행한다. 두 작업 디렉터리는 해당 시험 전용으로 새로 만든다.

    printf '%s\n' 'offline-backup-rehearsal' > fixture.txt
    sha256sum fixture.txt > fixture.sha256
    gpg --homedir /ABS/public-home --batch --compress-algo none --recipient 'APPROVED_SUBKEY_FINGERPRINT!' --output fixture.gpg --encrypt fixture.txt

fixture.gpg와 fixture.sha256을 격리 장비로 가져온 뒤 다음을 실행한다. 비밀키 암호는 pinentry에 직접 입력한다. 해시 확인 종료 코드가 0이고 승인된 두 매체와 지문을 기록해야 이 단계를 통과한다. 지정 매체가 공란인 현재는 현장 왕복 미실행이다.

    gpg --homedir /ABS/external-key-home --output fixture.txt --decrypt fixture.gpg
    sha256sum --check fixture.sha256

정지 명령은 터미널과 다른 세션에서 잠금을 보유한다. 정지 요청을 보낸 세대의 서버가 여전히 응답하면 복구 성공으로 인정하지 않는다. 타이머 실패 시 저널과 현재 알림을 먼저 확인한다. 새 작업의 정지 전 정상 점검을 통과하면 기존 알림은 .previous- 접미사가 붙은 파일로 보존한다.
