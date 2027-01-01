"""Run the actual project-role command with disposable inputs."""
from test_single_project_owner import site, approval, api, business_login, studio_business, uid, enable, rights
from pathlib import Path
import json
import os
import subprocess
import sys
import pytest

pytestmark = pytest.mark.postgres


def test_command(site):
    a=site
    pid=a.create()
    u=uid(a,"requester")
    version=enable(a)
    cmd=[sys.executable,"tools/provision_project_role.py","--tenant",str(a.tenant),"--project",pid,
         "--user-id",u,"--role","owner","--single-owner"]
    def call(*args):
        proc=subprocess.run([*cmd,*args],env={**os.environ,"INV_PROVISION_DSN":a.e.owner},
                            capture_output=True,timeout=20)
        assert proc.returncode==0
        return json.loads(proc.stdout)
    preview=call("--check")
    assert preview["changes"][0]["singleApprovalVersion"]==version
    assert call("--apply","--confirm",preview["confirm"],"--reason","disposable trial")["applied"]
    assert call("--check")["changes"]==[]
    assert rights(a,pid)==(True,True,True,version)
