# 영구 퇴역 뒤 백업 문서와 복원 문서 작성 도구

`write_restore_records.py` 한 파일이다. 후보 저장소 밖에서 쓰는 운영 도구이며 후보 코드를 바꾸지 않는다.
`record-restore`(`tools/node_withdrawal_command.py`)에 넣을 두 문서의 **서명할 원문**만 만든다.

- 문서의 값은 DB, 서명된 퇴역 기록, 독립 복원 도구의 결과, 암호화한 백업 파일에서만 읽는다. 사람이 넣는 것은 경로뿐이다.
- 서명하지 않는다. 서명 키를 받지 않는다. DB 거래는 언제나 되돌린다. 배정을 열지 않는다.
- 하나라도 맞지 않으면 파일을 하나도 만들지 않고 이유를 적고 끝난다.

**검토와 승인 전에는 현장에서 쓰지 않는다.** 승인된 파일의 sha256을 먼저 대조한다.
이 도구는 후보 9의 검증 파일 여섯 개를 sha256으로 확인하고 부른다. 그 파일이 바뀐 후보에서는 멈춘다. 그때는 다시 검토한다.

## 언제 쓰는가

`SEQUENCE` 2-0-2절 6단계다. 영구 퇴역(`record`)이 끝났고, 배정이 닫혀 있고, 남은 노드가 세 대 이상일 때 쓴다.
교체 노드를 등록한 구성은 이 판에서 지원하지 않아 거절한다.

## 1. 남은 노드의 설정과 상태 백업

남은 노드마다 root로 한 번씩 실행한다. **노드를 멈추지 않는다.** 배정이 닫혀 있어 새 작업 기록이 생기지 않고, 배정을 다시 열 때는 15초 안의 새 신호가 필요하다.

- `WORKER_ROOT`: 그 노드의 `fixed-host.json`이 있는 폴더. 노드 번호와 두 폴더는 이 서명된 파일에서 읽으므로 손으로 적지 않는다.
- `RECIPIENT`: 복구 키의 공개 값. 제어 서버에서 `age-keygen -y "$KEY"`로 얻는다. 복구 키 자체는 노드로 보내지 않는다.
- `OUT`: 새로 만들 폴더의 절대 경로.

<!-- run:node -->
```bash
set -euo pipefail
umask 077
mapfile -t HOST < <(python3 -c 'import json,sys
d = json.load(open(sys.argv[1]))
print(d["node"], d["configSource"], d["stateSource"], sep="\n")' "$WORKER_ROOT/fixed-host.json")
NODE=${HOST[0]} CONFIG=${HOST[1]} STATE=${HOST[2]}
mkdir -m 700 "$OUT"
tar -C "$CONFIG" --numeric-owner --exclude=./state -cf - . | age -r "$RECIPIENT" -o "$OUT/$NODE-config.tar.age"
tar -C "$STATE" --numeric-owner -cf - . | age -r "$RECIPIENT" -o "$OUT/$NODE-state.tar.age"
sha256sum "$OUT"/*.tar.age
```

- 푼 내용은 디스크에 남지 않는다. `tar`에서 `age`로 바로 넘긴다. 설정 백업에는 노드의 개인 키가 들어 있으므로 암호화하지 않은 사본을 따로 만들지 않는다.
- 끝 값이 0이 아니면(예: `file changed as we read it`) `OUT` 폴더를 지우고 처음부터 다시 한다. 일부만 된 파일을 쓰지 않는다.
- 두 파일을 제어 서버로 옮긴 뒤 sha256이 같은지 본다. 옮길 때 파일 시각을 유지한다(`scp -p`).

## 2. DB 백업과 독립 복원

승인된 `pc3_restore.py`로 한다. 두 명령 모두 `--expect-renewal extended --ledger-owner <역할>`을 넣는다(`SEQUENCE` 6단계 ②).

- 갱신과 마감, 퇴역이 모두 끝난 뒤에 백업한다. 백업한 뒤에 퇴역이나 마감 기록이 늘면 이 도구가 거절한다.
- `backup`이 만든 폴더의 `manifest.json`과 `restore`의 표준 출력을 한 글자도 바꾸지 않고 제어 서버에 둔다. 표준 출력은 `> restore-result.json`으로 받는다.

## 3. 암호화 백업 폴더 만들기

제어 서버에서 root로 한다. `KEY`는 복구 키 파일, `SNAPSHOT`은 `backup`이 만든 폴더, `INBOX`는 노드에서 받은 파일이 있는 폴더, `BACKUPS`는 새로 만들 폴더다.

<!-- run:server -->
```bash
set -euo pipefail
umask 077
mkdir -m 700 "$BACKUPS"
age -r "$(age-keygen -y "$KEY")" -o "$BACKUPS/control-db.dump.age" "$SNAPSHOT/snapshot.dump"
install -p -m 600 -o root -g root "$INBOX"/*.tar.age "$BACKUPS"/
sha256sum "$BACKUPS"/*
```

- 이 폴더에는 `control-db.dump.age`와 남은 노드마다 `<노드 번호>-config.tar.age`, `<노드 번호>-state.tar.age`만 둔다. 다른 파일이 있으면 거절한다.
- 위쪽 폴더까지 모두 root 소유이고 다른 계정이 쓸 수 없어야 한다. `/tmp` 아래는 안 된다.
- `record-restore`가 끝나면 암호화하지 않은 `snapshot.dump`를 지운다. 암호화한 폴더와 복구 키는 배정을 다시 연 뒤에도 보관한다.

## 4. 문서 만들기

`record-restore`를 실행하는 곳(제어 서버의 조립된 갱신 패키지)에서 같은 `PYTHONPATH`로 root가 실행한다. 이 도구 파일도 root 소유 폴더에 둔다.

```bash
PYTHONPATH="$NORMAL/deploy/lan:$NORMAL/tools:$REPO:$REPO/src:$REPO/services/control-plane/src" \
python -B write_restore_records.py --state "$STATE" --commits "$COMMITS" --backups "$BACKUPS" \
  --recovery-identity "$KEY" --manifest "$SNAPSHOT/manifest.json" --restore-result "$RESULT" --output "$RECORDS"
```

`RECORDS`는 아직 없는 폴더의 절대 경로다. 성공하면 이 네 파일이 생기고, 화면에는 sha256과 만료 시각, 노드 번호만 나온다.

| 파일 | 쓰임 |
|---|---|
| `backup.json`, `restore.json` | `record-restore`의 `--backup`, `--restore`에 그대로 넣는다 |
| `backup.to-sign`, `restore.to-sign` | 서명자가 서명할 바이트. 목적 문자열과 0 한 바이트 뒤에 문서를 붙인 것 |

**만료는 만든 때부터 4시간이다.** 두 사람의 서명, `record-restore`, 배정 재개 승인과 `clear`까지 이 안에 끝낸다. 지나면 새 폴더로 다시 만든다. 백업과 복원은 다시 하지 않아도 된다. 배정 관문의 번호가 바뀌었을 때도 다시 만든다.

## 5. 서명과 기록

백업 서명자와 복원 서명자는 서로 다른 사람이고 키도 다르다. 각자 화면의 sha256과 받은 파일이 같은지, 문서의 노드와 퇴역 영수증이 맞는지 본 뒤 자기 키가 있는 곳에서 서명한다. 결과는 64바이트다.

<!-- run:sign -->
```bash
openssl pkeyutl -sign -rawin -inkey "$SIGNING_KEY" -in "$RECORD.to-sign" -out "$RECORD.sig"
```

`RECORD`는 `…/backup` 또는 `…/restore`다. 그다음은 `SEQUENCE` 6단계 ③의 `record-restore` 그대로다.

복원 서명자가 확인하는 것: DB는 독립 복원 도구가 실제로 복원해 대조했다. **노드 백업은 실제 노드에 되돌려 본 것이 아니다.** 이 도구가 끝까지 복호화해 온전한 tar인지, 설정 백업이 그 노드의 현재 인증서를 담고 있는지, 상태 백업에 기록 폴더와 `peer-policy.json`이 있는지까지만 본다.

## 거절하는 경우

| 화면의 이유 | 뜻과 할 일 |
|---|---|
| `백업이 빠졌습니다`, `백업 폴더에 다른 파일이 있습니다` | 남은 노드 명단과 폴더가 다르다. 빠진 노드를 백업하거나 다른 파일을 뺀다 |
| `…이 이 노드의 현재 인증서를 담고 있지 않습니다` | 다른 노드의 백업이거나 갱신 전 백업이다. 그 노드를 다시 백업한다 |
| `암호를 복구 키로 풀 수 없습니다`, `backup ciphertext authentication failed` | 다른 키로 암호화했거나 파일이 상했다 |
| `암호화한 DB 백업이 복원으로 확인한 백업과 다릅니다` | 복원해 본 백업과 다른 파일을 암호화했다 |
| `restored backup belongs to another database` | 다른 DB나 다른 판의 백업이다 |
| `restored backup predates the withdrawal`, `새로 백업하세요`, `퇴역보다 먼저 만들어졌습니다` | 지난 백업이다. 새로 백업하고 복원한다 |
| `restore time is outside this withdrawal` | 복원 시각이 퇴역보다 앞서거나 지금보다 뒤다 |
| `independent restore did not verify this backup` | 복원 결과가 실패했거나 이 목록의 결과가 아니다 |
| `배정이 닫혀 있지 않습니다` | 배정이 열려 있다. 먼저 상황을 확인한다 |
| `열린 통로와 퇴역 기록의 남은 노드가 다릅니다` | 명단에 없는 통로가 열려 있거나 남은 노드의 통로가 닫혔다 |
| `현재 통로에 완료된 마감이 없습니다` | 그 노드의 갱신 마감이 끝나지 않았다 |
| `후보와 다릅니다` | 후보의 검증 코드가 검토한 것과 다르다. 이 도구를 쓰지 말고 알린다 |

괄호 안에 오류 종류만 나오면(예: `(LockNotAvailable)`) DB나 파일 오류다. 비밀이 섞일 수 있어 내용은 적지 않는다.

## 이 도구로 알 수 없는 것

- 상태 백업이 어느 노드의 것인지는 내용으로 확인하지 못한다. 1절의 명령은 두 파일을 한 번에 만들고 이름을 서명된 파일에서 읽는다. 이름을 손으로 바꾸지 않는다.
- 노드 백업으로 실제 노드를 되살릴 수 있는지는 확인하지 않는다.
- 남은 노드의 15초 안 신호는 `clear`가 확인한다.
