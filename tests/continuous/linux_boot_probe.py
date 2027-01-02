"""Hosted Linux exercise only. No verdict on Windows K1 or owner actions."""
import os
from continuity import require
from job_channels import hosted

def bind(c, later):
    hosted()
    require(os.environ.get("GITHUB_REF")=="refs/heads/ci/codex/s11-link" and
            later.c is c and "k1_check" not in c and "s13_boot_register" not in c, "isolated trial only")
    seen=[]
    def probe(slot,purpose):
        hosted()
        require(purpose=="boot" and len(seen)<4 and slot=="node"+str(len(seen)+1),"boot order")
        require(later.call("pc5","/usr/bin/docker --host=unix:///var/run/docker.sock ps -q").strip()=="","running container")
        seen.append(slot)
        c["db_log"]("S13_LINUX_EMPTY_ENGINE_WINDOWS_K1_UNVERIFIED")
        return True
    c["surrogates"].append("Linux PC5 empty engine only. Windows K1 and operator not verified.")
    c["k1_check"]=probe
    return seen
