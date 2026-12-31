umask 077
python3 field-supplement/prepare_counts.py "$R7" "$NEW_COUNT_TOOLS" || exit 1
sudo python3 -B "$NEW_COUNT_TOOLS/supervisor.py" --backup "$BACKUP" --distribution "$KC" --key-home "$USB_GPG" --approval "$RESTORE_APPROVAL"
