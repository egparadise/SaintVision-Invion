( start || exit
CONFIG='<작성한 설정 파일>' FAR_HOST='<계정@복원 PC>' FAR_WAL='<NB-90a의 폴더>' SEEN='<PC3의 WAL용 연결 폴더>'
filled "$FAR_HOST" "$FAR_WAL"; files "$CONFIG"; ready REPO SEEN PYTHON_BIN; : "${REPO:?}" "${SEEN:?}" "${PYTHON_BIN:?}"
[[ $FAR_WAL =~ ^/[A-Za-z0-9._/-]+$ && $FAR_HOST =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9.:-]+$ && $SEEN =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo '중단: 복원 PC나 폴더의 형식이 다릅니다' >&2; exit 2; }
[ "$(id -u)" != 0 ] && docker version >/dev/null || { echo '중단: Docker를 쓸 수 있는 일반 계정으로 하세요' >&2; exit 2; }
"$PYTHON_BIN" -I -c 'import json, sys; raise SystemExit(json.load(open(sys.argv[1]))["offsite"] != sys.argv[2])' "$CONFIG" "$SEEN/wal" || { echo '중단: 설정 파일의 offsite가 SEEN 아래의 wal 폴더가 아닙니다' >&2; exit 2; }
"$PYTHON_BIN" -I -c 'import json, os, sys; c = json.load(open(sys.argv[1])); raise SystemExit(any(os.path.realpath(c[k]).startswith(("/home/", "/root/", "/run/user/", "/tmp/", "/var/tmp/")) for k in ("archive", "backups", "offsite")))' "$CONFIG" || { echo '중단: 타이머가 읽지 못하는 자리입니다. 세 폴더를 /home, /root, /run/user, /tmp 밖에 두세요' >&2; exit 2; }
[ -z "$(ls -A -- "$SEEN")" ] && ! mountpoint -q -- "$SEEN" || { echo '중단: 연결 폴더가 비어 있지 않거나 이미 연결됐습니다' >&2; exit 2; }
sudo -v </dev/tty
work="$(mktemp -d "${PRIVATE:?}/pitr.XXXXXX")"
printf 'FAR=%s:%s\nSEEN=%s\n' "$FAR_HOST" "$FAR_WAL" "$SEEN" >"$work/offsite.env"; printf '[Service]\nUser=%s\n' "$(id -un)" >"$work/account.conf"
[ -d /etc/saintvision ] || sudo install -d -m 0755 /etc/saintvision
sudo install -m 0640 -g "$(id -gn)" "$CONFIG" /etc/saintvision/pitr.json; sudo install -m 0600 "$work/offsite.env" /etc/saintvision/pitr-offsite.env
[ -r /etc/saintvision/pitr.json ] || { echo '중단: 이 계정이 /etc/saintvision/pitr.json을 읽지 못합니다. 폴더 권한을 바꾸지 말고 보고하세요' >&2; exit 2; }
for unit in sv-pitr-offsite sv-pitr-collect; do sudo install -D -m 0644 "$work/account.conf" "/etc/systemd/system/$unit.service.d/account.conf"; done
sudo install -m 0644 "$REPO/deploy/release/sv-pitr-offsite.service" /etc/systemd/system/
sudo systemctl daemon-reload; sudo systemctl enable --now sv-pitr-offsite.service
for i in $(seq 30); do mountpoint -q -- "$SEEN" && break; sleep 1; done
mountpoint -q -- "$SEEN" || { echo '중단: 복원 PC가 연결되지 않았습니다. journalctl -u sv-pitr-offsite.service를 확인하세요' >&2; exit 2; }
[ -d "$SEEN/wal" ] || { echo '중단: 복원 PC의 폴더에 wal 폴더가 없습니다. NB-90a를 확인하세요' >&2; exit 2; }
"$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json offsite-init
ssh -o BatchMode=yes "$FAR_HOST" "test -f '$FAR_WAL/wal/.sv-wal-offsite'" || { echo '중단: 표식이 복원 PC에 없습니다. PC3에 쓰였을 수 있으니 켜지 말고 보고하세요' >&2; exit 2; }
echo OFFSITE_READY
)
