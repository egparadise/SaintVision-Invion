"""Read the local seal under the very same lock used by sv-round."""
import fcntl
import os
from pathlib import Path
import re
import stat
import sys

sys.path[:0] = ["/opt/saintvision/repo/tools", "/opt/saintvision/repo/deploy/lan"]
import node_offline_renewal as r
from node_issuance_authority import parse, verify
from node_transition_approval import NODE, secure

def need(value):
    if not value:
        raise ValueError("unconfirmed")

def raw(p):
    info = secure(p).lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 1048576)
    return p.read_bytes()

def main(slot, ca_pin, body_pin, signature):
    need(os.geteuid() == 0 and re.fullmatch("node[1-4]",slot))
    need(all(re.fullmatch("[a-f0-9]{64}",p) for p in (ca_pin,body_pin)))
    home = Path("/etc/saintvision/sv-approval")
    with secure(Path("/run/sv-round.lock")).open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        need(raw(home/"slot")==slot.encode())
        mine = parse(raw(Path("/srv/saintvision-node")/slot/"worker/fixed-host.json"))
        policy = Path("/etc/sudoers.d/sv-relay")
        h = r.digest(raw(policy))
        mode = stat.S_IMODE(policy.stat().st_mode)
        before = ("88062da26c48839fb7ff7f50af0cb6910418294606f775b607d197dfa33d4d5d" if slot=="node3"
                  else "d847044b7deefdc4983d11d8090df7320e5863a024e01f78441b38e1af7c488d")
        after = "4785087fcb5822f14c819b936764a57774a03ca9057d9c8c72b8e6ce43617059"
        need(h in {before,after} and r.digest(raw(Path("/usr/local/share/sv-access/sudoers-sv-relay-renewal")))==after)
        # sv-round creates the replacement with 0440 masked by 0077.
        need(mode==0o440 or (h==after and mode==0o400))
        state = "OPEN"
        if os.path.lexists(home/"ca.pem"):
            ca = raw(home/"ca.pem")
            need(r.digest(ca)==ca_pin)
            r.chain(ca,r.now())
            state = "CA_ONLY"
        if os.path.lexists(home/"scope.json"):
            need(state=="CA_ONLY")
            data = raw(home/"scope.json")
            scope = parse(data)
            need(set(scope)=={"tenant","epoch","nodes"} and type(scope["nodes"]) is dict)
            need(all(NODE.fullmatch(value) for value in scope["nodes"].values()) and len(set(scope["nodes"].values()))==5)
            need(data==r.canonical(scope) and sorted(scope["nodes"])==["node"+str(i) for i in range(1,6)])
            need(scope["nodes"][slot]==mine["node"] and all(scope[k]==mine[k] for k in ("tenant","epoch")))
            body = r.canonical(dict(scope=scope,ca=ca_pin))
            need(r.digest(body)==body_pin)
            verify(home,"bootstrap",signature,b"saintvision/renewal-scope/v1\0"+body)
            state = "SIGNED"
        if h==after:
            need(state=="SIGNED")
            state = "SEALED"
        print("SEAL_STATUS",slot,state)

if __name__=="__main__":
    try:
        main(*sys.argv[1:])
    except Exception:
        sys.exit("STOP: seal state unconfirmed")
