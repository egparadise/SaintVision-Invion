#!/bin/sh
# Install with a root-owned fixed configuration; SSH authorized_keys restricts this command.
set -eu
case "${SSH_ORIGINAL_COMMAND:-}" in
    writer) exec /usr/bin/python3 -B /opt/idp-cutover/writer_probe.py /etc/idp-cutover/writer.json ;;
    attempt|success|failure|watch|reconcile|abandon|minimum) action=$SSH_ORIGINAL_COMMAND ;;
    *) exit 2 ;;
esac
exec /usr/bin/python3 -B /opt/idp-cutover/cutover.py "$action" /etc/idp-cutover/transaction.json

