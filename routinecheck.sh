# 1) 읽기 역할 profile 사전 검사 (누락 표가 나오면 중단하고 목록을 검토한 뒤에만 2번 실행)
INV_AUDIT_DSN="$SOURCE_DSN" INV_TRANSITION_OPERATOR="$OPERATOR" \
  python tools/check_transition_definer_profile.py --expect transition
