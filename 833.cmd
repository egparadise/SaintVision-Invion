bash -euo pipefail -c '
  : "${APPROVED_PULSE_CONFIG:?APPROVED_PULSE_CONFIG 미설정}"
  # 1) 모든 입력·설정·유닛 검사 및 기존 파일 미존재 확인을 설치 전에 완료한다(하나라도 실패 시 파일 무변경 중단).
  test -f guard-pulse.py
  test ! -L guard-pulse.py
  test -s "$APPROVED_PULSE_CONFIG"
  test ! -L "$APPROVED_PULSE_CONFIG"
  test -f units/idp-guard-pulse.service
  test ! -L units/idp-guard-pulse.service
  test -f units/idp-guard-pulse.timer
  test ! -L units/idp-guard-pulse.timer
  test -x /usr/bin/python3
  if grep -nF /fixture units/idp-guard-pulse.service; then exit 1; fi
  systemd-analyze verify units/idp-guard-pulse.service units/idp-guard-pulse.timer
  for target in ./guard/guard-pulse.py ./conf/guard-pulse.json ./units-out/idp-guard-pulse.service ./units-out/idp-guard-pulse.timer; do
    if test -e "$target" || test -L "$target"; then
      echo "기존 파일이 이미 존재해 덮어쓰기를 중단합니다: $target" >&2
      exit 1
    fi
  done
  # 2) 사전 검사가 모두 통과한 뒤에만 설치·기동한다.
  sudo install -d -m 0755 ./guard ./conf
  sudo install -m 0644 guard-pulse.py ./guard/guard-pulse.py
  sudo install -m 0640 -o root -g idp-monitor "$APPROVED_PULSE_CONFIG" ./conf/guard-pulse.json
  sudo install -d -o idp-monitor -g idp-monitor -m 0700 ./data
  test -r ./guard/guard-pulse.py
  test -r ./conf/guard-pulse.json
  sudo -u idp-monitor test -w ./data
  sudo install -m 0644 units/idp-guard-pulse.service units/idp-guard-pulse.timer ./units-out/
  sudo systemctl daemon-reload
  sudo systemctl enable --now idp-guard-pulse.timer
  systemctl list-timers --all idp-guard-pulse.timer
  sudo systemctl start idp-guard-pulse.service
  journalctl -u idp-guard-pulse.service -n 10 --no-pager
'
