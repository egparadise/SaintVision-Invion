"""Put the field blocks where the existing rehearsal calls the same steps. Disposable checkout only."""
import os, pathlib, shutil
here, tests = pathlib.Path(__file__).resolve().parent, pathlib.Path("tests")
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
(tests / "failed_upgrade.py").rename(tests / "failed_upgrade_base.py"); shutil.copy(here / "failed_upgrade.py", tests)
with (tests / "failed_upgrade_commands.sh").open("a", encoding="utf-8") as f:
    f.write('\nfield() { python tests/failed_upgrade.py "$@"; }\nbefore_migration() { field before-migration "$1"; }\nstart_candidate() { field start "$1"; }\nlegacy() { field rollback "$1" "$2"; }\n')
p = tests / "failed_upgrade.sh"; s = p.read_text(encoding="utf-8")
for old, new in (('reject_bad_lists "postgres minio"\n', 'reject_bad_lists "postgres minio"\nfield receipt-refusals\n'),
                 ("step inspect-candidate inspect_candidate\n", "step inspect-candidate field candidate\n"),
                 ("step previous-ready ready\n", "step previous-ready ready\nstep inspect-returned field returned\n")):
    assert s.count(old) == 1, old; s = s.replace(old, new)
p.write_text(s, encoding="utf-8", newline="\n")
