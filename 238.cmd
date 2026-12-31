docker exec fixture psql -U postgres -d saintvision -Atqc \
  "SELECT count(*) FROM public.nodes b LEFT JOIN inv.business_node_links l USING(tenant_id,node_id) WHERE b.tenant_id='fixture' AND b.status='active' AND l.node_id IS NULL;"
python tools/link_business_node.py --tenant fixture
