CREATE FUNCTION sv_transition.approved_kill(p_tenant uuid,p_epoch uuid)
RETURNS TABLE(gate_version bigint,approval_id uuid,gate_mode text,gate_mode_version bigint)
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $body$
SELECT g.version, a.approval_id,a.approval_mode,a.approval_mode_version
          FROM inv.tenant_controls g
          JOIN inv.containment_approvals a ON a.tenant_id=g.tenant_id
          JOIN inv.containment_requests q ON q.tenant_id=g.tenant_id
               AND q.request_id=a.consumed_request_id AND q.operation=a.operation
         WHERE g.tenant_id=p_tenant AND p_tenant=nullif(current_setting('inv.tenant_id',true),'')::uuid AND g.kill_switch AND a.operation='kill'
           AND a.recovery_epoch=p_epoch AND a.status='consumed'
           AND a.gate_version=g.version-1 AND a.expected_version=a.gate_version
           AND q.response->>'approvalId'=a.approval_id::text
           AND ((a.approval_mode='single-operator' AND EXISTS (
               SELECT FROM inv.single_use_proof(a.tenant_id,'containment',a.approval_id::text) p
               WHERE p.decision='protective' AND p.digest=a.content_digest
                 AND p.use_ref=a.consumed_request_id::text AND p.approval_mode_version=a.approval_mode_version
           )) OR (a.approval_mode='independent-two' AND (SELECT count(*)=2 AND count(DISTINCT v.person_id)=2
                       AND bool_and(v.decision='approve' AND v.person_id<>a.requester_person_id)
                  FROM inv.containment_votes v
                 WHERE v.tenant_id=a.tenant_id AND v.approval_id=a.approval_id)))
         FOR SHARE OF g
$body$;
REVOKE ALL ON FUNCTION sv_transition.approved_kill(uuid,uuid) FROM PUBLIC;
