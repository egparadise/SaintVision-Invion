( start || exit
COMMITS='<커밋 영수증 폴더. 다시 할 때도 같은 경로>'
filled "$COMMITS"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" commit-leaf-rotation-batch --bundle "${BUNDLE:?}" --output "$COMMITS"
)
