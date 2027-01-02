"""Private disposable channels. All ordinary users must already exist."""
from contextlib import contextmanager
from pathlib import PurePosixPath as P
import os,re,subprocess,time,shlex
from continuity import require

def hosted():
    require(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and
            os.environ.get("GITHUB_ACTIONS")=="true" and
            os.environ.get("GITHUB_REF")=="refs/heads/ci/codex/h2-upgrade" and
            os.geteuid()==0,"hosted runner only")

