"""Issue and check disposable follow-up approvals against measured, persistent fixture state."""
from datetime import datetime, timedelta, timezone
import json
import time
from uuid import uuid4

from cryptography.hazmat.primitives import serialization

from five_fleet_bootstrap import private_write
import node_membership_approval as membership
import node_transition_approval as transition


def sign(home, folder, doc, domain):
    key = serialization.load_pem_private_key((home/"offline"/"approval.key").read_bytes(),
                                             (home/"offline"/"approval.password").read_bytes())
    raw = json.dumps(doc,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    signature = key.sign(domain+raw)
    trust = home/"bootstrap-trust"
    if domain == transition.DOMAIN:
        transition.read_approval(raw,signature,trust=trust)
    elif domain == membership.DOMAIN:
        membership.verify(raw,signature,trust)
    else:
        raise ValueError("unknown synthetic approval purpose")
    private_write(folder/"approval.json",raw)
    private_write(folder/"approval.sig",signature)
    return folder


def membership_grant(commands, request, slot, current_approval):
    from five_fleet_measurements import measure
    from pathlib import Path
    channels, _ = measure(request)
    current = json.loads((current_approval/"approval.json").read_bytes())
    addition = current["enrollments"][slot]
    state = commands.state
    journal = json.loads((state / "leaf-rotation-batch.json").read_bytes())
    if journal["phase"] != "finalized":
        raise ValueError("membership approval requires the actual closed predecessor")
    batch_raw = (Path(journal["bundlePath"])/"batch.json").read_bytes()
    if transition.digest(batch_raw) != journal["batchDigest"]:
        raise ValueError("prior batch differs from journal")
    archive = state/"leaf-rotation-finalized"/(journal["batchId"]+".json")
    before = sorted(ch.node_id for ch in channels.values())
    doc=dict(id=str(uuid4()),purpose=membership.PURPOSE,tenant=request["tenant"],epoch=request["epoch"],
             previousArchive=transition.digest(archive.read_bytes()),before=before,after=sorted([*before,addition["id"]]),
             added=addition["id"],certificate=addition["leaf"],generation={"node1":1,"node5":2}[slot],
             expires=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat())
    return sign(commands.home,commands.home/"approvals"/("membership-"+slot),doc,membership.DOMAIN)


def succeed(commands, previous, label, lifetime):
    source = json.loads((previous/"approval.json").read_bytes())
    def signature(checkpoint):
        doc = dict(source,operation=str(uuid4()),succession=checkpoint,
                   expires=(datetime.now(timezone.utc)+lifetime).isoformat())
        return sign(commands.home,commands.home/"approvals"/label,doc,transition.DOMAIN)
    return commands.succeed_expired(previous,source["operation"],signature)


def wait_short_grant_expiry(grant):
    expiry = datetime.fromisoformat(json.loads((grant/"approval.json").read_bytes())["expires"])
    seconds = (expiry - datetime.now(timezone.utc)).total_seconds()
    if seconds > 30:
        raise ValueError("expected a short-lived synthetic approval")
    time.sleep(max(0,seconds)+0.05)
