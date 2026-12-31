python tools/provision_project_role.py --tenant fixture --cleanup --check
# changes가 비어 있지 않으면 대상 항목을 검토한 뒤 적용:
python tools/provision_project_role.py --tenant fixture --cleanup --apply --confirm fixture --reason "fixture"
# 적용 뒤 다시 조회해 빈 목록 확인:
python tools/provision_project_role.py --tenant fixture --cleanup --check
