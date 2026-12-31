"""A node seals one synchronous file read for its one import lease."""

import base64
import hashlib
import time
from uuid import UUID

from cryptography.exceptions import InvalidSignature

from .errors import DomainError
from .node_channels import ChannelProof
from .node_transport import strict_json
from .storage_sampling import Challenge, SampleItem, canonical, certificate_key, verify_sample

DOMAIN = b"saintvision/model-import-stop/v1\x00"


def fetch(client, request):
    channel = ChannelProof(**request["challenge"]["channel"])
    envelope, der = client._request(
        channel, {"challenge": base64.b64encode(canonical(request)).decode()},
        "/v1/storage/model-import", "NodeStorageSignedSample",
        timeout=6, include_peer_certificate=True,
    )
    return {"envelope": envelope, "certificate": base64.b64encode(der).decode()}


def verify_stop(request, record):
    raw = request["challenge"]
    channel = ChannelProof(**raw["channel"])
    challenge = Challenge(**{**raw, "channel": channel,
                            "items": tuple(SampleItem(**r) for r in raw["items"])})
    try:
        envelope = record["envelope"]
        payload = base64.b64decode(envelope["payload"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        der = base64.b64decode(record["certificate"], validate=True)
        result = strict_json(payload)
        stopped = result["stoppedAt"]
        if (type(stopped) is not int or not challenge.issued_at <= stopped <= int(time.time())
                or set(result) != {"requestSha256", "stoppedAt", "stopReceipt", "sample"}
                or result["requestSha256"] != hashlib.sha256(canonical(request)).hexdigest()
                or str(UUID(result["stopReceipt"])) != result["stopReceipt"]):
            raise ValueError
        certificate_key(der, channel, stopped).verify(signature, DOMAIN + payload)
    except (InvalidSignature, KeyError, ValueError, TypeError, AttributeError):
        raise DomainError("MODEL-0005", "Unverified import stop receipt") from None
    healthy = False
    if result["sample"] is not None:
        try:
            sample = verify_sample(challenge, result["sample"], certificate_der=der)
            healthy = (sample.sample_healthy and sample.sampled == sample.examined == 1
                       and sample.observed_at <= stopped)
        except DomainError:
            # An expired/invalid observation cannot authorize publication.
            # The separately signed stop remains useful for cleanup.
            pass
    return result["stopReceipt"], healthy
