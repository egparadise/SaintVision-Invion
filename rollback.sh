# 1단계: 이전 설정으로 서비스 복귀 (하나라도 실패하면 즉시 중단, 관문은 유지)
bash -euo pipefail -c '
  set -a; . ./previous.env; set +a
  : "${INV_RELEASE_ROLLBACK_MANIFEST:?}" "${INV_RELEASE_BACKUP_RECEIPT:?}"
  bash deploy/release/fixture-services.sh config
  bash deploy/release/fixture-services.sh rollback
  bash deploy/release/fixture-services.sh ps
'
