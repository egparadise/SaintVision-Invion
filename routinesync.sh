# 2) 검토가 끝난 누락 SELECT 권한만 보정한 뒤, 1번 검사를 다시 통과한 다음 백업한다
python tools/install_transition_guards.py sync-reader --ledger-owner "$OPERATOR"
