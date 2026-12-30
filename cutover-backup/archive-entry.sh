#!/bin/sh
# Root-owned forced command, with restrict and pinned transport identity.
set -eu
case "${SSH_ORIGINAL_COMMAND:-}" in
  archive) set -- engine.py engine.json ;;
  launcher) set -- launcher_probe.py launcher.json ;;
  writer) set -- writer_probe.py writer.json ;;
  *) exit 2 ;;
esac
exec /usr/bin/python3 -IB "/opt/idp-cutover/$1" "/etc/idp-cutover/$2"
