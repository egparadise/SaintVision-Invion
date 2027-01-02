( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
TENANT='<조직 UUID>'
[[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: TENANT 형식이 아닙니다' >&2; exit 2; }
on() { docker ps -q --filter "name=^/saintvision-$1\$"; }
for c in worker observer; do FOUND="$(on "$c")"; [ -z "$FOUND" ] || { echo "중단: saintvision-$c가 켜져 있습니다. API만 켠 상태가 아니므로 아무것도 멈추지 않았습니다" >&2; exit 2; }; done
FOUND="$(on control-plane)"; [ -z "$FOUND" ] || docker stop -t 30 saintvision-control-plane >/dev/null
for c in control-plane worker observer control-plane-approval-only; do FOUND="$(on "$c")"; [ -z "$FOUND" ] || { echo "중단: saintvision-$c가 켜져 있습니다" >&2; exit 3; }; done
NOW="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "SELECT concat_ws(' ', (SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'), (SELECT count(*) FROM inv.resource_leases l JOIN inv.resources x USING(tenant_id,resource_id) WHERE l.tenant_id='$TENANT' AND l.released_at IS NULL AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)), (SELECT count(*) FROM inv.execution_deliveries x WHERE x.tenant_id='$TENANT' AND x.phase IN ('queued','uncertain') AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)), (SELECT count(*) FROM inv.execution_sessions x WHERE x.tenant_id='$TENANT' AND x.node_state<>'stopped' AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)))")" || { echo '중단: DB에서 상태를 읽지 못했습니다. 세 서버는 멈춰 있습니다' >&2; exit 3; }
echo "차단, 임대, 보내는 중, 열린 작업 창 순서: $NOW"
[ "$NOW" = 't 0 0 0' ] || { echo '중단: 세 서버는 멈췄지만 배정 차단과 새 작업 0이 아닙니다. 다음으로 가지 않고 알립니다' >&2; exit 3; }
echo "API_ONLY_STOPPED $(date -u +%FT%TZ)"
)
