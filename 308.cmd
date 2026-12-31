set -eu
install -o root -g root -m 0700 maintain.sh ./deployed/maintain.sh
install -o root -g root -m 0644 sv-upload-proof.conf ./tmpfiles/
install -o root -g root -m 0644 sv-upload-*.service sv-upload-*.timer ./units-out/
systemd-tmpfiles --create ./tmpfiles/sv-upload-proof.conf
systemd-analyze verify ./units-out/sv-upload-*.service ./units-out/sv-upload-*.timer
systemctl daemon-reload
systemctl start sv-upload-writer.service
systemctl enable --now sv-upload-writer.timer
systemctl start sv-upload-maintain.service
systemctl enable --now sv-upload-maintain.timer
systemctl list-timers 'sv-upload-*'
