set -eu
sudo install -d -m 0755 ./guard ./conf
sudo install -m 0644 guard-pulse.py ./guard/guard-pulse.py
# 사전에 작성·검토한 운영 설정을 설치한다. 입력에는 승인된 SSH·경보 경로와 운영 history 경로가 들어 있어야 한다.
test -s "$APPROVED_PULSE_CONFIG"
sudo install -m 0640 -o root -g idp-monitor "$APPROVED_PULSE_CONFIG" ./conf/guard-pulse.json
sudo install -d -o idp-monitor -g idp-monitor -m 0700 ./data
systemd-analyze verify units/idp-guard-pulse.service units/idp-guard-pulse.timer
test -x /usr/bin/python3
test -r ./guard/guard-pulse.py
test -r ./conf/guard-pulse.json
sudo -u idp-monitor test -w ./data
if grep -nF /fixture units/idp-guard-pulse.service; then exit 1; fi
sudo install -m 0644 units/idp-guard-pulse.service units/idp-guard-pulse.timer ./units-out/
sudo systemctl daemon-reload
sudo systemctl enable --now idp-guard-pulse.timer
systemctl list-timers --all idp-guard-pulse.timer
sudo systemctl start idp-guard-pulse.service
journalctl -u idp-guard-pulse.service -n 10 --no-pager
