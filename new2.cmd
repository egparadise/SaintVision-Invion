bash -euo pipefail -c '
  bash deploy/release/pc3-services.sh config
  bash deploy/release/pc3-services.sh preflight
  bash deploy/release/pc3-services.sh ps
  bash deploy/release/pc3-services.sh up
'
