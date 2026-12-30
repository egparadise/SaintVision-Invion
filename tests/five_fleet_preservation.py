"""Install two independent fixture approvals for the fourth, channel-less SQL row."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from five_fleet_bootstrap import private_write
from node_preserved_registration import PURPOSE, measure, preserve
from node_transition_approval import TRUST, digest


def preserve_fixture(request, conn):
    tenant, epoch, node = request["tenant"], request["epoch"], request["preservedNode"]
    scope = tenant, epoch, node
    evidence = {"purpose":"synthetic-registration-origin", "node":node, "tenant":tenant, "epoch":epoch,
                "resolution":"confirmed", "sourceDigest":digest(request["runId"].encode())}
    evidence_raw = json.dumps(evidence,sort_keys=True).encode()
    approval = dict(purpose=PURPOSE, authorization=str(uuid4()), tenant=tenant, epoch=epoch,
                    node=node, status="offline", channelAbsent=True, rowDigest=measure(conn,*scope),
                    reason="Known synthetic unlinked fixture registration",
                    identityEvidence=digest(evidence_raw), requester=str(uuid4()),
                    expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
    raw = json.dumps(approval, sort_keys=True, separators=(",",":")).encode()
    signatures = {}
    for _ in range(2):
        person = str(uuid4())
        key = Ed25519PrivateKey.generate()
        public = key.public_key()
        directory = TRUST/"preserved-registration-approvers"/person
        fmt = serialization.PublicFormat.SubjectPublicKeyInfo
        private_write(directory/"approver.pub", public.public_bytes(serialization.Encoding.PEM,fmt))
        private_write(directory/"approver.spki-sha256",digest(public.public_bytes(serialization.Encoding.DER,fmt)).encode())
        signatures[person] = key.sign(PURPOSE.encode() + b"\0" + raw)
    preserve(conn,raw,signatures,TRUST,tenant,epoch,evidence_raw)
