( start || exit
umask 077
STEP=''; STATE=''; IMAGES=''; IMAGES_SHA=''; SELECTED=''
TENANT=''; EPOCH=''; BASE=''
DIR=''; API_SHA=''; WORKER_SHA=''; BINDINGS=''; BINDINGS_SHA=''; OLD=''
D=/root/c19-inputs
printf '%s  %s\n' 9c2226737c2ae5bf5c5aedd7ae7a6298282f222f9c7551f7b1365dd5ff883e69 "$D/site_inputs.py" | sha256sum -c -
[[ -x /usr/bin/jq ]]
args=("$STEP" "$APPROVED_SHA" "$STATE" "$IMAGES" "$IMAGES_SHA" "$SELECTED")
case "$STEP" in
preview) ;;
install|source)
  args+=("$TENANT" "$EPOCH" "$BASE")
  if [[ $STEP = source ]]; then args+=("$DIR" "$API_SHA" "$WORKER_SHA" "$BINDINGS" "$BINDINGS_SHA" "$OLD"); fi ;;
*) exit 2;;
esac
filled "${args[@]}"
"$PYTHON_BIN" -IB "$D/site_inputs.py" "${args[@]}"
)
