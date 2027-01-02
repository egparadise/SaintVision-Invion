( start || exit
EXTRA=('<미설치 중단: --previous-archive 파일 --peer-floor-observations 폴더. 없으면 비움>')
filled "${EXTRA[@]}"; echo "추가 인자: ${EXTRA[*]:-없음}"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" authorize-renewal-departure --bundle "${BUNDLE:?}" --departure "${DIR:?}" --revocations "${REG:?}" --check "${LIVE[@]:?NB-41b를 먼저 하세요}" "${EXTRA[@]}" </dev/tty
)
