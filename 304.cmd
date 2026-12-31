bash -euo pipefail -c '
  : "${CONFIG:?CONFIG 미설정}"
  python3 field-supplement/api_switch.py plan "$CONFIG"
'
