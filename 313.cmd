bash -euo pipefail -c '
  : "${CONFIG:?CONFIG 미설정}" "${PIN:?PIN 미설정}"
  python3 field-supplement/api_switch.py verify-old "$CONFIG" --approved-config-sha256 "$PIN"
  python3 field-supplement/api_switch.py forward "$CONFIG" --approved-config-sha256 "$PIN"
  python3 field-supplement/api_switch.py verify-new "$CONFIG" --approved-config-sha256 "$PIN"
'
