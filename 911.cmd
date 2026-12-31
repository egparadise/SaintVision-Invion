bash -euo pipefail -c '
  # 1) 모든 원본 파일 존재·유닛 검증 및 대상 파일 미존재를 설치 전에 먼저 확인한다(하나라도 누락·충돌 시 파일 무변경 중단).
  py_files=(cutover.py cold.py engine.py launcher_probe.py launch-inventory.py writer_probe.py timeline.py)
  for f in "${py_files[@]}"; do
    test -f "cutover-backup/$f"
    test ! -L "cutover-backup/$f"
    if test -e "./target/$f" || test -L "./target/$f"; then
      echo "기존 파일이 이미 존재해 덮어쓰기를 중단합니다: ./target/$f" >&2
      exit 1
    fi
  done
  test -f cutover-backup/witness-entry.sh
  test ! -L cutover-backup/witness-entry.sh
  if test -e ./target/witness-entry.sh || test -L ./target/witness-entry.sh; then
    echo "기존 파일이 이미 존재해 덮어쓰기를 중단합니다: ./target/witness-entry.sh" >&2
    exit 1
  fi
  for u in idp-cutover-alarm.service idp-cutover-alarm.timer; do
    test -f "units/$u"
    test ! -L "units/$u"
    if test -e "./units-out/$u" || test -L "./units-out/$u"; then
      echo "기존 유닛이 이미 존재해 덮어쓰기를 중단합니다: ./units-out/$u" >&2
      exit 1
    fi
  done
  systemd-analyze verify units/idp-cutover-alarm.service units/idp-cutover-alarm.timer
  # 2) 사전 확인이 모두 통과한 뒤에만 설치·기동한다.
  sudo install -d -m 0755 ./target
  sudo install -m 0644 cutover-backup/cutover.py cutover-backup/cold.py cutover-backup/engine.py cutover-backup/launcher_probe.py cutover-backup/launch-inventory.py cutover-backup/writer_probe.py cutover-backup/timeline.py ./target/
  sudo install -m 0755 cutover-backup/witness-entry.sh ./target/
  sudo install -m 0644 units/idp-cutover-alarm.service units/idp-cutover-alarm.timer ./units-out/
  sudo systemctl daemon-reload
  sudo systemctl enable --now idp-cutover-alarm.timer
  systemctl is-enabled idp-cutover-alarm.timer
  systemctl is-active idp-cutover-alarm.timer
'
