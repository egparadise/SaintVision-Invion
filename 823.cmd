set -eu
sudo install -d -m 0755 ./target
sudo install -m 0644 cutover-backup/cutover.py cutover-backup/cold.py cutover-backup/engine.py cutover-backup/launcher_probe.py cutover-backup/launch-inventory.py cutover-backup/writer_probe.py cutover-backup/timeline.py ./target/
sudo install -m 0755 cutover-backup/witness-entry.sh ./target/
systemd-analyze verify units/idp-cutover-alarm.service units/idp-cutover-alarm.timer
sudo install -m 0644 units/idp-cutover-alarm.service units/idp-cutover-alarm.timer ./units-out/
sudo systemctl daemon-reload
sudo systemctl enable --now idp-cutover-alarm.timer
systemctl is-enabled idp-cutover-alarm.timer
systemctl is-active idp-cutover-alarm.timer
