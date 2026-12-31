bash -euo pipefail -c '
  tenant="${1:?조직UUID 미지정}"
  python tools/provision_upload_limits.py --tenant "$tenant" --check
  python tools/provision_upload_limits.py --tenant "$tenant" --max-bytes 1073741824 --max-active 2 --check
' _ '12345678-abcd-abcd-abcd-123456789012'
