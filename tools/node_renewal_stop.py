"""One in-memory challenge per running host command. No transport authority."""

import hashlib
import json
import secrets
import time
import os
from pathlib import Path
from cryptography.exceptions import InvalidSignature

DOMAIN = b"saintvision/node/regular-renewal/stop/v1\0"
TTL = 20


def canonical(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(doc):
    return hashlib.sha256(canonical(doc)).hexdigest()


def binding(attempt, tenant, node, epoch, batch, publication, container, proposal):
    return dict(
        attempt=str(attempt),
        tenant=str(tenant),
        node=node,
        epoch=str(epoch),
        batch=batch,
        publication=publication,
        container=container,
        proposal=proposal,
    )


def publish(path, doc):
    path = Path(path)
    import tempfile

    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(canonical(doc))
            f.flush()
            os.fsync(f.fileno())
        os.link(name, path)
    finally:
        os.unlink(name)


class Challenge:
    def __init__(self, scope, observe):
        self.started = time.monotonic()
        self.used = False
        self.request = dict(scope, nonce=secrets.token_hex(32), requestedAt=int(time.time()))
        self.request["floor"] = observe(digest(self.request))

    def consume(self, reply, public):
        if self.used:
            raise ValueError("spent stop challenge")
        self.used = True
        body = reply["body"]
        signed = DOMAIN + canonical(body)
        try:
            public.verify(bytes.fromhex(reply["signature"]), signed)
        except InvalidSignature as exc:
            raise ValueError("incorrect stop signature") from exc
        issued = body["issuedAt"]
        now = time.time()
        if (
            type(issued) is not int
            or canonical(body)
            != canonical(dict(self.request, issuedAt=issued, expiresAt=issued + TTL))
            or not self.request["requestedAt"] - 2 <= issued <= now + 2
            or not 0 <= time.monotonic() - self.started < TTL
            or now >= issued + TTL - 2
            or abs(now - self.request["requestedAt"] - (time.monotonic() - self.started)) > 2
        ):
            raise ValueError("stop scope, nonce or clock differs")

        self.deadline = min(self.started + TTL, time.monotonic() + issued + TTL - 2 - now)
        self.expires = issued + TTL - 2

    def before_stop(self, container):
        if (
            not getattr(self, "deadline", 0)
            or time.monotonic() >= self.deadline
            or time.time() >= self.expires
            or self.request["container"] != container
        ):
            raise ValueError("missing, expired or wrong stop authority")
        self.deadline = 0

    def exchange(self, folder, public):
        from node_transition_approval import secure, unique

        folder = secure(folder)
        token = self.request["nonce"]
        publish(folder / (token + ".request.json"), self.request)
        answer = folder / (token + ".reply.json")
        while time.monotonic() - self.started < TTL:
            if answer.exists():
                data = secure(answer).read_bytes()
                if len(data) > 65536:
                    raise ValueError("oversize stop response")
                self.consume(json.loads(data, object_pairs_hook=unique), public)
                return
            time.sleep(0.05)
        raise TimeoutError("stop response missing")


def check_reissue(scope, prior, floor, proposal, now):
    """The DB pins the exact proposal, including its original overlap deadline."""
    from datetime import datetime
    from deploy.lan.peer_policy_phase import strict, match_floor

    if not proposal or hashlib.sha256(proposal).hexdigest() != scope["proposal"]:
        raise ValueError("original renewal proposal required")
    manifest = strict(proposal)
    expires = datetime.fromisoformat(manifest["overlapExpiresAt"].replace("Z", "+00:00"))
    if (expires.tzinfo is None or now + TTL >= expires.timestamp()
            or (manifest["tenantId"], manifest["nodeId"], manifest["recoveryEpoch"]) !=
               (scope["tenant"], scope["node"], scope["epoch"])
            or prior["process_sha256"] != floor["servingInstanceSHA256"]
            or prior["executable_sha256"] != floor["servingExecutableSHA256"]):
        raise ValueError("renewal expired or serving instance differs")
    match_floor(floor, manifest, "current" if scope["publication"] == "install" else "overlap")


def issue(renewal, request, certificate, signing_key, *, proposal=None):
    """The caller publishes only after the transaction has committed."""
    from inv.containment import require_idle_node
    from deploy.lan.peer_policy_phase import verify_floor
    import re

    with renewal.db.transaction(renewal.node.tenant_id) as c:
        require_idle_node(c, renewal.node.node_id, statuses=("online", "draining"))
        channel = c.execute(
            "SELECT * FROM inv.node_channels WHERE node_id=%s AND enabled FOR SHARE",
            (renewal.node.node_id,),
        ).fetchone()
        s = renewal._scope(c)
        if not s["container_id"] or not s["proposal_sha256"] or not channel:
            raise ValueError("incomplete stop binding")
        locked = c.execute(
            """SELECT phase FROM inv.node_renewal_fences WHERE attempt_id=%s FOR UPDATE""",
            (renewal.key[0],),
        ).fetchone()
        if not locked or locked["phase"] != "restarting":
            raise ValueError("restart fence required")
        prior = latest(c, renewal.key[0])
        now = int(
            c.execute("SELECT extract(epoch from clock_timestamp()) AS seconds").fetchone()[
                "seconds"
            ]
        )
        if prior and not prior["expired"]:
            raise ValueError("outstanding stop reply")
        scope = binding(*renewal.key, s["container_id"], s["proposal_sha256"])
        expected = dict(scope, nonce=request["nonce"], requestedAt=request["requestedAt"])
        if (
            not re.fullmatch("[0-9a-f]{64}", request["nonce"])
            or type(request["requestedAt"]) is not int
            or not -2 <= now - request["requestedAt"] < TTL - 2
            or canonical(request) != canonical(dict(expected, floor=request["floor"]))
        ):
            raise ValueError("unbound stop request")
        floor = verify_floor(
            request["floor"],
            certificate,
            dict(tenantId=scope["tenant"], nodeId=scope["node"], epoch=scope["epoch"]),
            nonce=digest(expected),
        )
        if "servingInstanceSHA256" not in floor:
            raise ValueError("signed process instance required")
        if (
            channel["certificate_sha256"] != floor["certificateDER_SHA256"]
            or str(channel["recovery_epoch"]) != scope["epoch"]
            or channel["version"] != s["channel_version"] - int(scope["publication"] == "install")
            or floor["peerPolicyVersion"] + 1 != s["policy_version"]
        ):
            raise ValueError("pre-stop channel or floor differs")
        if prior:
            if request["nonce"] == prior["nonce"]:
                raise ValueError("fresh stop challenge required")
            check_reissue(scope, prior, floor, proposal, now)
        body = dict(request, issuedAt=now, expiresAt=now + TTL)
        reply = dict(body=body, signature=signing_key.sign(DOMAIN + canonical(body)).hex())
        c.execute(
            """INSERT INTO inv.renewal_stop_events(attempt_id,nonce,kind,process_sha256,executable_sha256,evidence_sha256,expires_at)
           VALUES(%s,%s,'issued',%s,%s,%s,to_timestamp(%s))""",
            (
                renewal.key[0],
                request["nonce"],
                floor["servingInstanceSHA256"],
                floor["servingExecutableSHA256"],
                digest(reply),
                now + TTL,
            ),
        )
    return reply


def latest(c, attempt):
    return c.execute(
        """SELECT *,clock_timestamp()>expires_at AS expired FROM inv.renewal_stop_events
        WHERE attempt_id=%s AND kind='issued' ORDER BY expires_at DESC LIMIT 1""",
        (attempt,),
    ).fetchone()
