bash -euo pipefail -c '
  tenant="${1:?조직UUID 미지정}" confirm="${2:?확인값 미지정}" reason="${3:?사유 미지정}"
  python tools/provision_project_role.py --tenant "$tenant" --cleanup --apply --confirm "$confirm" --reason "$reason"
  python tools/provision_project_role.py --tenant "$tenant" --cleanup --check
' _ '12345678-abcd-abcd-abcd-123456789012' 'fixture' 'fixture'
