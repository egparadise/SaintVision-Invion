( start || exit
umask 077
STEP=''; STATE=''; IMAGES=''; IMAGES_SHA=''; SELECTED=''
TENANT=''; EPOCH=''; BASE=''
DIR=''; API_SHA=''; WORKER_SHA=''; BINDINGS=''; BINDINGS_SHA=''; OLD=''
D=/root/c19-inputs
printf '%s  %s\n' b8936e91048dec9b3153b70a235e93ad6b71d808e3944357b24dc01599bef964 "$D/site_inputs.py" | sha256sum -c -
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
