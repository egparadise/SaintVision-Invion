bash -euo pipefail -c '
  tenant="${1:?조직UUID 미지정}" node="${2:?노드ID 미지정}" confirm="${3:?confirmation 해시 미지정}"
  python tools/link_business_node.py --tenant "$tenant" --node "$node" --confirm "$confirm"
  python tools/link_business_node.py --tenant "$tenant"
' _ '12345678-abcd-abcd-abcd-123456789012' 'fixture' 'fixture'
