# cc0565aca2f5d5ad391854bd7bc781abe5afb1fab1305c14ce79f41c2a24aea6
bash -euo pipefail -c '
  set -a; . /etc/saintvision/upload/previous.env; set +a
  export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="${1:?}" INV_RELEASE_APPROVED_SHA="${1:?}"
  export INV_RELEASE_BACKUP_RECEIPT="${2:?}" INV_RELEASE_ROLLBACK_MANIFEST="${3:?}"
  bash deploy/release/pc3-services.sh rollback
  bash deploy/release/pc3-services.sh ps
' _ '72af3e4257462a98f6af2e7c55ddae05adbcefed' '/tmp/window backup.json' '/tmp/previous inspection.json'
