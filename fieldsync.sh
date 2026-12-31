# 2) 누락 SELECT 검토 완료 후 보정하고, 1번 검사를 다시 통과한 뒤 백업한다.
python tools/install_transition_guards.py sync-reader --ledger-owner "$OPERATOR"
