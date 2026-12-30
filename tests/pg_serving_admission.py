"""Capture the serving matrix's upstream first record before touching any device."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from contextlib import contextmanager

from cryptography.hazmat.primitives import serialization

from five_fleet_bootstrap import private_write
from five_fleet_first_record import admit
from node_transition_approval import TRUST


def first_record(tmp, doc, dsn, approval, signature, trust, operator):
    if os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true" or not tmp.is_relative_to("/var/lib"):
        raise ValueError("isolated synthetic mount namespace required")
    workspace = tmp/"upstream"
    initial = workspace/"operator/approvals/initial"
    private_write(initial/"approval.json", approval.read_bytes())
    private_write(initial/"approval.sig", signature.read_bytes())
    private_write(workspace/"policy-signing/transition-operator-key.pem",
                  operator.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    devices = {}
    for role,row in (doc["nodes"] | doc["enrollments"]).items():
        config = workspace/"nodes"/role/"config"
        state = config/"state"
        state.mkdir(mode=0o700,parents=True)
        old = tmp/("active-"+role)
        if old.exists():
            for f in old.iterdir():
                if f.is_file():
                    shutil.copyfile(f,config/f.name)
        else:
            i = role[-1]
            for source,destination in ((tmp/(role+".csr"),"request.pem"),
                                       (tmp/("fixture-"+i+".key"),"node-key.pem")):
                private_write(config/destination,source.read_bytes())
        devices[role]=dict(nodeId=row["id"],config=str(config),state=str(state))
    TRUST.mkdir(exist_ok=True,parents=True,mode=0o755)
    subprocess.run(["mount","--bind",trust,TRUST],check=True)
    try:
        admit(dict(workspace=str(workspace),database={"dsn":dsn},nodes=devices,tenant=doc["tenant"],
                   epoch=doc["epoch"],runId="serving"),initial)
    finally:
        subprocess.run(["umount",TRUST],check=True)
