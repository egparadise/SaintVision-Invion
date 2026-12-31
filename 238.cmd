bash -euo pipefail -c '
  tenant="${1:?조직UUID 미지정}"
  [[ "$tenant" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]
  docker exec fixture psql -X -v ON_ERROR_STOP=1 -U postgres -d saintvision -Atqc \
    "SELECT count(*) FROM public.nodes b LEFT JOIN inv.business_node_links l USING(tenant_id,node_id) WHERE b.tenant_id='\''$tenant'\'' AND b.status='\''active'\'' AND l.node_id IS NULL;"
  python tools/link_business_node.py --tenant "$tenant"
' _ '12345678-abcd-abcd-abcd-123456789012'
