import sys
from pathlib import Path
tests = Path(sys.argv[1]); text = (tests / "pg_founding_crash.py").read_text()
for old, new in (
    ('        boundary("begin", (uses, [(op, "prepared")], 1, 0))\n', '        hook.begin_phase(cli, state, trust, approval_path, db, runtime, snapshot_db, (uses, [(op, "prepared")], 1, 0))\n'),
    ('        boundary("enroll", (uses, [(op, "switched")], 6, 0))\n', '        hook.switched_phase(cli, state, trust, approval_path, snapshot_db, (uses, [(op, "switched")], 6, 0))\n'),
    ('        cli("release-lock")\n', '        hook.complete_phase(state, trust, origin)\n'),
    ("import psycopg\n", "import psycopg\nimport begin_lock_hook as hook\n")):
    assert text.count(old) == 1, old; text = text.replace(old, new)
(tests / "pg_begin_lock.py").write_text(text)
