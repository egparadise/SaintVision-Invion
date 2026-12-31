python3 - <<'PY'
import json, os
from pathlib import Path
os.umask(0o077)
c=json.loads(Path('./approval.json').read_text())
c.update(ca='fixture',api_ready='fixture',api_container='fixture',api_jwks_path='fixture',backup_dir='fixture',public_key_home='fixture',startup_reserve_evidence='fixture')
with open('./backup-approval.json','x') as out: json.dump(c,out,indent=2)
PY
