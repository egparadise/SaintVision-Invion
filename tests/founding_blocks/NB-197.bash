( start || exit
umask 077
STEP=''; STATE=''; IMAGES=''; IMAGES_SHA=''; SELECTED=''
TENANT=''; EPOCH=''; BASE=''
DIR=''; API_SHA=''; WORKER_SHA=''; BINDINGS=''; BINDINGS_SHA=''; OLD=''
D=/root/c19-inputs
printf '%s  %s\n' f67f84311af7bfa5acea818dadba56bbfcfbbe757ae89d28e828d8e7b749be75 "$D/site_inputs.py" | sha256sum -c -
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
