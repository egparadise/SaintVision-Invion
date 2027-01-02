"""Disposable isolated launcher, used only for the shortened NB-214 calls."""
import hashlib,os,sys
from pathlib import Path
def main():
    import pwd
    if not (sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()!=0 and
            os.getuid()==os.geteuid()==pwd.getpwnam("runner").pw_uid and
            os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and
            os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('GITHUB_REF')=='refs/heads/ci/codex/new-inputs-s04'):
        print("TRIAL_REFUSED_0");raise SystemExit(2)
    folder=Path('/var/lib/continuous-trial/tools')
    target=folder/'pitr_archive.py'
    expected='e2c593d6c6332d2848c95c921c40f9bd25f5ce80cf8392bd6b295bd6f95fed2e'
    if sys.argv[1]!=str(folder) or target.resolve(strict=True)!=target or (folder/'__pycache__').exists():print("TRIAL_REFUSED_1");raise SystemExit(2)
    launcher=folder.parent/"wal_import_trace.py"
    if Path(__file__)!=launcher or launcher.resolve(strict=True)!=launcher:print("TRIAL_REFUSED_2");raise SystemExit(2)
    if any(not p.is_file() or p.stat().st_nlink!=1 for p in (target,launcher)):print("TRIAL_REFUSED_3");raise SystemExit(2)
    for p in (launcher,target,*target.parents):
        if p.stat().st_uid or p.stat().st_mode & 0o022:print("TRIAL_REFUSED_4");raise SystemExit(2)
    if hashlib.sha256(target.read_bytes()).hexdigest()!=expected:print("TRIAL_REFUSED_5");raise SystemExit(2)
    sys.argv[0]='-'
    try:
        exec(compile(sys.stdin.buffer.read(),'<stdin>','exec'),{'__name__':'__main__','__file__':'<stdin>'})
    finally:
        actual=Path(sys.modules['pitr_archive'].__file__).resolve(strict=True)
        digest=hashlib.sha256(actual.read_bytes()).hexdigest()
        if actual!=target or digest!=expected:print("TRIAL_REFUSED_6");raise SystemExit(2)
        print('TRIAL_MODULE',actual,digest)
if __name__=='__main__':main()
