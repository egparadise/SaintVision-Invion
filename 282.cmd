python3 field-supplement/api_switch.py plan "$CONFIG"
# 결과의 old/new 지문을 CONFIG.plans에 넣은 후 독립 검토한 최종 CONFIG 해시를 PIN으로 입력
python3 field-supplement/api_switch.py verify-old "$CONFIG" --approved-config-sha256 "$PIN" || exit 1
python3 field-supplement/api_switch.py forward "$CONFIG" --approved-config-sha256 "$PIN" || exit 1
python3 field-supplement/api_switch.py verify-new "$CONFIG" --approved-config-sha256 "$PIN"
# 담당자의 복구 지시가 있을 때만
python3 field-supplement/api_switch.py reverse "$CONFIG" --approved-config-sha256 "$PIN"
