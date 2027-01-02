"""S0 read-only inventory. Print no account details, login URLs, or raw diagnostics."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from s2_loopback import PORTAL, extend, get_client, require, subset, unique


def inventory(read, owner_id):
    total = read("users/count")
    require(type(total) is int and total > 0)
    users = {}
    while True:
        page = read("users", "-q", "first=" + str(len(users)), "-q", "max=100",
                    "-q", "briefRepresentation=false", "--fields", "id,requiredActions")
        require(type(page) is list and len(page) <= 100)
        if not page:
            break
        for user in page:
            uid = user["id"]
            require("requiredActions" in user)
            actions = user["requiredActions"]
            require(type(uid) is str and uid and uid not in users and len(users) < total)
            require(type(actions) is list and all(type(x) is str and x for x in actions))
            users[uid] = "CONFIGURE_TOTP" in actions
    require(len(users) == total and owner_id in users)
    return users


def portal(read):
    # Use the same JSON representation as S2, including nested attributes.
    rows = read("clients", "-q", "clientId=" + PORTAL)
    require(type(rows) is list and all(type(row) is dict for row in rows))
    fields = ("id", "clientId", "protocol", "publicClient", "standardFlowEnabled",
              "enabled", "redirectUris", "webOrigins", "attributes")
    return [{k: row[k] for k in fields if k in row} for row in rows]


def check(read, owner_id):
    require(re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}",owner_id))
    rows = portal(read)
    users = inventory(read, owner_id)
    require(users == inventory(read, owner_id) and rows == portal(read))
    try:
        extend(subset(get_client(lambda *_: rows, PORTAL)))
        matched = 1
    except (ValueError, KeyError, TypeError, AttributeError):
        matched = 0
    pending = sum(flag for uid,flag in users.items() if uid != owner_id)
    print("PORTAL_MATCH", matched, "OTHER_OTP_PENDING", pending, flush=True)
    require(matched == 1 and pending == 0)


def cli():
    require(len(sys.argv)==1)
    require(os.environ["S0_LOGIN_PORT"] == "8443")
    host = os.environ["S0_LOGIN_HOST"]
    require(re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host))
    require(os.environ["S0_LOGIN_ID"] == os.environ["IDP_ID"])
    realm, rid, owner, cid = [os.environ[k] for k in ("REALM","REALM_ID","OWNER_ID","IDP_ID")]
    require(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*",realm) and rid and re.fullmatch("[a-f0-9]{64}",cid))
    def run(*args):
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=90, check=True).stdout
    require(run("docker","inspect","--type","container","--format","{{.Id}} {{.State.Running}}",cid
                ).decode().strip()==cid+" true")
    def read(path,*args):
        command = ["docker","exec",cid,"/opt/keycloak/bin/kcadm.sh","get",path,
                   "--server","https://"+host+":8443","--realm","master"]
        if path != "realms/"+realm:
            command.extend(["-r",realm])
        return json.loads(run(*command,*args), object_pairs_hook=unique)
    def verify():
        result = read("realms/"+realm,"--fields","id,realm")
        require(result["id"]==rid and result["realm"]==realm)
    verify()
    check(read,owner)
    verify()
    print("OK S0_LOGIN")


if __name__ == "__main__":
    try:
        cli()
    except Exception:
        print("STOP S0_LOGIN",file=sys.stderr)
        sys.exit(1)
