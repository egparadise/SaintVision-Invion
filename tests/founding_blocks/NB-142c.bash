( start || exit
BATCH='<따로 적어 둔 batch.json의 SHA-256 64자>' OPERATION='<창설 작업 번호 UUID>'
[[ $BATCH =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 해시를 고치세요' >&2; exit 2; }
MOVED="/etc/saintvision/renewal-bundle/$BATCH"; F="/etc/saintvision/s14-files/$BATCH/finalize"
if [ ! -e "$MOVED" ]; then # PC3에는 옮긴 사본이 없다. 제품이 준비한 원본을 쓴다
  HOLD=/etc/saintvision/node-transition-approval/layout-state; files "$HOLD"
  MOVED="$("$PY" -I -B -c 'import json,pathlib,sys; print(json.loads((pathlib.Path(pathlib.Path(sys.argv[1]).read_text().strip())/"leaf-rotation-batch.json").read_text())["bundlePath"])' "$HOLD")" || { echo '중단: PC3의 원본 묶음을 찾지 못했습니다' >&2; exit 2; }
fi
files "$MOVED/batch.json"; printf '%s  %s\n' "$BATCH" "$MOVED/batch.json" | sha256sum -c --status || { echo '중단: 묶음이 적은 해시와 다릅니다' >&2; exit 2; }
COMMIT="$F/commit-receipt.json" RELEASE="$F/permit.json" SIGNATURE="$F/permit.sig"
[[ $OPERATION =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: 작업 번호를 고치세요' >&2; exit 2; }
files "$COMMIT" "$RELEASE" "$SIGNATURE" "$MOVED/nodes/$THIS_NODE/rotation.json"
save "$THIS_NODE.json" "$PY" "${NORMAL:?}/deploy/lan/worker_leaf_rotation.py" finalize --worker-root "${ROOT:?}" --bundle "$MOVED/nodes/$THIS_NODE" --commit-receipt "$COMMIT" --first-operation "$OPERATION" --first-batch-manifest "$MOVED/batch.json" --first-release "$RELEASE" --first-release-signature "$SIGNATURE"
)
