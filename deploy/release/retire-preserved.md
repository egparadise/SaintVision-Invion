> **다음 판 검토용 초안. 배포 및 현장 사용 금지.** 4ce44ebf 검토 결과 이번 후보에서 제외했다.
> 다음 판에서 남은 승인 기한이 24시간을 넘으면 거절하고 경계 시험을 추가한다.
> 제거 전용 키 위치를 분리하고 소유자가 지문을 대조해 설치한다.
> 동일 이름과 다른 OID인 DB의 거절 시험, 스키마 덤프 비교, 승인 만료 후 이미 제거됐는지 확인하는 안내를 추가한다.
> pc3_restore.py를 포함하고 정규 판정에 등록한 뒤 다시 검토한다.
> 이번 후보에서 보관 DB를 제거하는 예행은 GitHub 일회용 합성 환경에서만 수행한다.

# 01b-1 보관 DB 제거 전 확인

이 절차는 0074로 되돌린 뒤 다시 갱신하려는 경우에만 쓴다. 보관 DB를 지우면 역교체가 불가능하다.
실제 PC3 작업에는 조정자의 별도 지시와 소유자 확인이 모두 필요하다. 이 문서와 예행 결과 자체는 승인이 아니다.

1. 쓰기, 관찰과 서비스를 정지하고 유지보수 창을 독점한다. 다른 관리자의 DB 생성, 이름 변경, 접속과 권한 변경도 중지한다.
   PostgreSQL의 DROP DATABASE는 트랜잭션 밖에서 이름으로 실행된다. 도구의 권고 잠금은 같은 도구끼리만 직렬화한다.
   작업 창을 독점할 수 없으면 중단한다.
2. 승인된 82184b9cf8fcec60e8d5c2568ce8cfc48ca2a6ab의 tools/pc3_restore.py를 이 도구 옆에 원본 그대로 둔다.
   전용 서비스 파일로 보관 DB에 연결해 0089_project_authority 새 백업을 만들고 같은 PG16 이미지로 독립 복원한다.
   복원 성공 JSON 원본과 백업 묶음을 비공개로 보관한다. 복원용 명령의 출력은 파일로 직접 받는다.
   DB 이름, 클러스터 번호, 보관 당시 OID와 현재 OID, 연결 한도 0과 백업 대상이 일치하는지 소유자가 확인한다.
3. 기존 node_fixed_backup.signed_document의 서명과 만료 방식, 설치된 운영자 공개키와 핀을 그대로 쓴다.
   해당 키가 소유자의 승인 키임을 확인할 수 없으면 진행하지 않는다. 목적은 saintvision/pc3-retire-preserved/v1이다.
   서명할 JSON은 purpose, operation(UUID v4), expires(UTC), database(정확한 보관 이름),
   databaseOid(정수), systemIdentifier(문자열), manifestSha256과 restoreSha256(복원 출력 원본 해시)을 포함한다.
   독립 복원 후 발급한 이 작업 전용 승인만 쓴다. 다른 목적의 서명은 받지 않는다.
4. INV_MIGRATION_DSN은 복귀한 0074 운영 DB를 가리킨다. 비공개 파일은 실행자 소유로 두고 다른 사용자 접근을 막는다.
   아래 확인 명령의 결과를 비공개 작업 기록에 남긴다.

```bash
python tools/retire_preserved_db.py --database "$PRESERVE_DB" --directory "$BACKUP_DIR" \
  --report "$RESTORE_JSON" --approval "$APPROVAL" --signature "$SIGNATURE"
```

5. checked와 승인 번호를 대조한다. 삭제가 승인된 경우에만 같은 명령에 `--execute`를 추가하고
   터미널에서 전체 DB 이름을 다시 입력한다. 다른 접속을 끊거나 역할을 변경하지 않는다.
   응답이 끊기면 같은 자료로 확인 명령부터 다시 실행한다. already-absent는 이름과 OID가 모두 없다는 뜻이고
   누가 삭제했는지는 증명하지 않는다. outcome-unknown 또는 absent-role-check-pending이면 재확인 전 진행하지 않는다.
   retired 또는 already-absent와 rolesReady=true, 종료 0을 모두 기록하고 새 0074 백업부터 다시 시작한다.
   종료 1은 역할 검사 보류, 2는 거절 또는 확인 미완료다. 이전 백업과 보관 DB의 검증된 백업을 유지한다.
