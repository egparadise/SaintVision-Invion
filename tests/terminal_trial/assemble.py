import os,hashlib
from pathlib import Path
patch={'restore': ['restore', '0fd39a696d7c436a856fcd7bad9b39ff327dd250f26d92b68193b6c50b5b1381', [(0, '#!/usr/bin/env bash\n'), (3, '# 01b-1 rollback restore & rename-swap script (same PostgreSQL 16 server).\n'), (4, '# Always run as a standalone file (never wrap with && inside a subshell):\n'), (5, '#   bash rollback-01b1-restore.sh\n'), (6, '# Required env: BACKUP_DIR, EXPECTED_MANIFEST_SHA256, EXPECTED_RECOVERY_EPOCH\n'), (7, '# Optional env: PG_CONTAINER (default saintvision-postgres), TARGET_DB (default saintvision),\n'), (8, '#               PRESERVE_SUFFIX (default UTC YYYYMMDD_HHMMSS)\n'), (41, '# (1) 세 가지 백업 무결성·가독성 확인 (하나라도 실패하면 운영 DB 무변경 즉시 중단)\n'), (53, '# (2) 대상 DB 정체(sourceOid·systemIdentifier) 및 이름 충돌 확인 (오대상 방어)\n'), (62, '# (3) PGDATA 디스크 여유 확인 (databaseBytes * 2 + 512 MiB 이상 필수)\n'), (74, '# (4) 교체 전 기존 운영 DB의 원래 연결 한도 기록 (3~5번 실패 시 원복용)\n'), (79, '# (5) manifest.json properties로 임시 DB 생성 후 pg_restore 전 properties 8개 필드 완전 일치 확인\n'), (115, '# (6) 임시 DB에 pg_restore 적재 후 버전·control_epoch 및 manifest.inventory(표 목록·행 수·순번) 전수 대조\n'), (165, '# Publish without overwriting another attempt. An intent alone never proves COMMIT.\n')]], 'swap': ['swapback', '58ebc515efec5f9bb9cddec23c829e09cefe97d6eacd3743f2f2b28292946d8a', [(0, '#!/usr/bin/env bash\n'), (1, '# Candidate 15. Preserve the failed restore and reinstate only the recorded original.\n'), (27, '# Digest and parse the same immutable bytes, including the terminal newline.\n')]]}
for src,(dst,pin,comments) in patch.items():
    rows=(Path('../reference/tests/swap-trial')/(src+'.sh')).read_text().replace(':-trial_one',':-saintvision-postgres').replace(':-fixture_a',':-saintvision').splitlines(keepends=True)[1:]
    for i,s in comments:rows.insert(i,s)
    data=''.join(rows).encode()
    assert hashlib.sha256(data).hexdigest()==pin
    print('script',pin)
    (Path(os.environ['RUNNER_TEMP'])/('rollback-01b1-'+dst+'.sh')).write_bytes(data)
