( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
TENANT='<조직 UUID>'
[[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: TENANT 형식이 아닙니다' >&2; exit 2; }
for c in control-plane worker observer control-plane-approval-only; do FOUND="$(docker ps -q --filter "name=^/saintvision-$c\$")"; [ -z "$FOUND" ] || { echo "중단: saintvision-$c가 켜져 있습니다. NB-219b부터 합니다" >&2; exit 2; }; done
q() { docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "$1"; }
NOW="$(q "SELECT concat_ws(' ', (SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'), (SELECT count(*) FROM inv.resource_leases l JOIN inv.resources x USING(tenant_id,resource_id) WHERE l.tenant_id='$TENANT' AND l.released_at IS NULL AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)), (SELECT count(*) FROM inv.execution_deliveries x WHERE x.tenant_id='$TENANT' AND x.phase IN ('queued','uncertain') AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)), (SELECT count(*) FROM inv.execution_sessions x WHERE x.tenant_id='$TENANT' AND x.node_state<>'stopped' AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)))")"
[ "$NOW" = 't 0 0 0' ] || { echo "중단: 배정 차단과 새 작업 0이 아닙니다: $NOW" >&2; exit 3; }
NODES="$(q "SELECT coalesce(json_agg(node_id ORDER BY node_id),'[]') FROM inv.node_channels WHERE tenant_id='$TENANT' AND enabled")"
"$PYTHON_BIN" -B - "${REPO:?}/tools" "$TENANT" "$NODES" <<'PY' || { echo '중단: 서명된 이탈 마감과 지금의 네 대를 확인하지 못했습니다. NB-154를 하지 않습니다' >&2; exit 3; }
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
def departed():
    """Only closed, signed departures of the product may explain a missing device. Nothing is written."""
    from build_normal_renewal_pilot import RESULT
    from node_renewal_survivors import history, validate_inventory
    from node_transition_approval import TRUST, digest, require, secure
    root = secure(Path(secure(TRUST / "renewal-package").read_text("utf8").strip()))
    script = secure(root / "tools/lan_pilot.py")
    require(digest(script.read_bytes()) == RESULT, "normal renewal package differs")
    sys.path.insert(0, str(script.parent))
    import lan_pilot as pilot
    require(Path(pilot.__file__) == script, "wrong installed pilot")
    path = secure(Path(secure(TRUST / "layout-state").read_text("utf8").strip()))
    with pilot.leaf_writer(path / "leaf-rotation.lock"):
        state = pilot.load(path)
        with pilot.psycopg.connect(state["adminDSN"], connect_timeout=5) as conn:
            records = history(conn, state)
            require(records and all(archive is not None for _, _, archive in records.values()), "no closed departure")
            active = set(validate_inventory(conn, pilot, path, state, records))
            conn.rollback()
        inactive = {row["nodeId"] for row in pilot.configured_nodes(state) if row.get("credentialRevoked")}
        require(inactive == set(records) and not active & inactive and len(active) == 4 and len(inactive) == 1,
                "exactly one signed departure is accepted")
        return state, active, inactive
try:
    known, active, gone = departed()
    if known["tenantId"] != sys.argv[2] or sorted(active) != json.loads(sys.argv[3]):
        raise ValueError("another membership")
except Exception as error:
    raise SystemExit("DEPARTURE_NOT_PROVED " + (str(error) if type(error) is ValueError else type(error).__name__))
print("DEPARTURE_PROVED active", len(active), "closed", len(gone))
PY
echo 'FOUR_NODE_RESTART_READY 이어서 NB-154(USE=renewed, 새 폴더와 새 볼륨), NB-197의 source, NB-155(GATE=closed)'
)
