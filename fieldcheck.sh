# 1) 사전 점검: 누락 표가 나오면 목록을 검토한 뒤에만 2번을 실행한다.
INV_AUDIT_DSN="$SOURCE_DSN" INV_TRANSITION_OPERATOR="$OPERATOR" \
  python tools/check_transition_definer_profile.py --expect transition
