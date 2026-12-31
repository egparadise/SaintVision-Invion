bash -euo pipefail -c '
  : "${CONFIG:?CONFIG 미설정}" "${PIN:?PIN 미설정}"
  python3 field-supplement/api_switch.py reverse "$CONFIG" --approved-config-sha256 "$PIN"
'
