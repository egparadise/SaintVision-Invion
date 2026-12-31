python tools/provision_upload_limits.py --tenant fixture --check
python tools/provision_upload_limits.py --tenant fixture --max-bytes 1073741824 --max-active 2 --check
python tools/provision_upload_limits.py --tenant fixture --max-bytes 1073741824 --max-active 2 --apply --confirm fixture --reason "fixture"
