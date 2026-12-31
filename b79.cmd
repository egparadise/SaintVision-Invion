-- transition operator rights
GRANT USAGE ON SCHEMA inv TO :"operator";
GRANT pg_read_all_stats TO :"operator" WITH INHERIT TRUE, SET FALSE;
GRANT SELECT (tenant_id,resource_id,node_id) ON inv.resources TO :"operator";
GRANT SELECT (tenant_id,resource_id,released_at) ON inv.resource_leases TO :"operator";
GRANT SELECT (tenant_id,project_id,run_id,node_id,command_id,claim_id) ON inv.tool_claims TO :"operator";
GRANT SELECT (tenant_id,command_id,claim_id) ON inv.node_stop_receipts TO :"operator";
GRANT SELECT (tenant_id,node_id,phase) ON inv.execution_deliveries TO :"operator";
GRANT SELECT (tenant_id,project_id,run_id,state) ON inv.runs TO :"operator";
GRANT SELECT (tenant_id,node_id,node_state) ON inv.execution_sessions TO :"operator";
GRANT SELECT,INSERT,UPDATE ON inv.nodes,inv.node_channels TO :"operator";
GRANT INSERT (tenant_id,node_id) ON inv.node_controls TO :"operator";
GRANT SELECT,UPDATE (singleton) ON inv.control_epoch TO :"operator";
GRANT INSERT ON inv.node_channel_audit TO :"operator";
GRANT USAGE ON ALL SEQUENCES IN SCHEMA inv TO :"operator";
