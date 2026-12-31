"""Bounded mTLS calls to an operator-pinned Node; no proxy, redirect or retry."""

import base64
from copy import deepcopy
import http.client
import json
from pathlib import Path
import os
import socket
import ssl
import stat
from threading import Timer
from time import monotonic
from .contracts import validate_contract
from .errors import DomainError
from .node_channels import NodeChannels, certificate_identity, endpoint_parts
from .node_execution import NodeReceiptStore
from .tooling import NodePrincipal


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError()
            result[key] = value
        return result

    def invalid(_):
        raise ValueError()

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise DomainError("NODE-0035", "Invalid Node response", 502) from None


def private_key(path):
    p = Path(path)
    info = p.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or (os.name != "nt" and info.st_mode & 0o077)
        or info.st_size > 65536
    ):
        raise ValueError()
    return str(p)


def bound_receipt(receipt, permit):
    """Refuse a stop receipt that is not for exactly this signed admission."""
    payload = strict_json(base64.b64decode(permit["payload"], validate=True))
    claim = payload["claim"]
    if (
        any(
            receipt[k] != claim[k]
            for k in (
                "claimId",
                "commandId",
                "tenantId",
                "nodeId",
                "projectId",
                "runId",
                "recoveryEpoch",
                "planDigest",
            )
        )
        or receipt["allocations"] != payload["allocations"]
    ):
        raise DomainError("NODE-0035", "Node response is not bound to the requested permit", 502)


#: Protocol 2 answers that say why a request was not taken.  None proves a stop.
LONG_RUN_REFUSALS = {
    429: ("NODE-0073", "Node execution capacity reached", 503),
    **{
        status: ("NODE-0074", "Node refused the renewable execution request", 409)
        for status in (400, 403, 404, 409, 410)
    },
}


class OneConnection(http.client.HTTPSConnection):
    _connected_once = False

    def connect(self):
        if self._connected_once:
            raise OSError("automatic reconnect prohibited")
        self._connected_once = True
        super().connect()


class NodeTLSClient:
    def __init__(self, *, ca_file, certificate_file, key_file, timeout=40):
        if type(timeout) not in (int, float) or not 0.1 <= timeout <= 40:
            raise DomainError("NODE-0031", "Invalid Node transport timeout", 422)
        try:
            # Build explicit trust without SSLKEYLOGFILE/system trust side effects.
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            self.context.load_verify_locations(cafile=str(ca_file))
            self.context.minimum_version = ssl.TLSVersion.TLSv1_3
            self.context.verify_flags |= ssl.VERIFY_X509_STRICT
            self.context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
            self.context.load_cert_chain(str(certificate_file), private_key(key_file))
        except (OSError, ValueError, ssl.SSLError):
            raise DomainError(
                "NODE-0031", "Explicit Node TLS credentials unavailable", 503
            ) from None
        self.timeout = timeout

    def exchange(self, channel, permit, *, observation_only=False, cancel_only=False):
        path = (
            "/v1/executions/cancel"
            if cancel_only
            else ("/v1/executions/receipts" if observation_only else "/v1/executions")
        )
        return self._request(channel, permit, path, "NodeExecutionResult")

    def probe(self, channel, request, *, timeout=None):
        validate_contract("NodeProbeInput", request)
        return self._request(channel, request, "/v1/heartbeats", "NodeProbeResult", timeout=timeout)

    def resource_snapshot(self, channel, request, *, timeout=None):
        validate_contract("NodeProbeInput", request)
        return self._request(channel, request, "/v1/snapshots", "NodeResourceSnapshot", timeout=timeout)

    def storage_sample(self, channel, challenge):
        from dataclasses import asdict
        import time
        from .storage_sampling import canonical

        challenge.validate(int(time.time()))
        if challenge.channel != channel:
            raise DomainError("NODE-0032", "Storage challenge channel differs", 403)
        value = strict_json(canonical(asdict(challenge)))
        validate_contract("NodeStorageChallenge", value)
        request = {"challenge": base64.b64encode(canonical(value)).decode("ascii")}
        validate_contract("NodeStorageSampleInput", request)
        # Return the actual pinned TLS leaf with the envelope for independent
        # signature verification and later durable evidence retention.
        return self._request(
            channel,
            request,
            "/v1/storage/sample",
            "NodeStorageSignedSample",
            timeout=6,
            include_peer_certificate=True,
        )

    def read_chunk(self, channel, request):
        validate_contract("NodeChunkInput", request)
        return self._request(channel, request, "/v1/objects/read", "NodeChunkResult")

    def terminal_frame(self, channel, request):
        validate_contract("NodeTerminalInput", request)
        return self._request(
            channel, request, "/v1/terminals/frame", "NodeTerminalResult", timeout=3
        )

    def quarantine(self, channel, request):
        """Record a durable reconciliation obligation on the authenticated Node."""

        validate_contract("BuildQuarantineRequest", request)
        return self._request(
            channel,
            request,
            "/v1/builds/quarantine",
            "BuildQuarantineReceipt",
            timeout=3,
        )

    def _long(
        self, channel, path, request, contract, response_contract, *, status=200, timeout=5
    ):
        validate_contract(contract, request)
        result = self._request(
            channel,
            request,
            "/v2/" + path,
            response_contract,
            timeout=timeout,
            expected_status=status,
            refusals=LONG_RUN_REFUSALS,
        )
        if result is not None and "items" in result and len(result["items"]) != len(request["items"]):
            raise DomainError("NODE-0035", "Node answered a different batch", 502)
        return result

    def capabilities(self, channel, nonce):
        return self._long(
            channel, "capabilities", {"nonce": nonce}, "NodeProbeInput", "NodeCapabilitiesV2"
        )

    def checkpoint_support(self, channel, image, *, timeout=3):
        return self._long(
            channel, "executions/checkpoint-support", {"imageDigest": image},
            "NodeCheckpointSupportRequestV2", "NodeCheckpointSupportResultV2", timeout=timeout,
        )

    def long_checkpoint(self, channel, request):
        return self._long(
            channel, "executions/checkpoint", request,
            "NodeCheckpointRequestV2", "NodeCheckpointResultV2", timeout=2,
        )

    def long_start(self, channel, request):
        return self._long(
            channel,
            "executions/start",
            request,
            "NodeStartRequestV2",
            "NodeExecutionStatusV2",
            status=202,
        )

    def long_cancel(self, channel, request):
        return self._long(
            channel,
            "executions/cancel",
            request,
            "NodeCancelRequestV2",
            "NodeExecutionStatusV2",
            status=202,
        )

    def long_renew(self, channel, items):
        return self._long(
            channel, "executions/renew", {"items": items}, "NodeRenewRequestV2", "NodeRenewResultV2"
        )

    def long_status(self, channel, items):
        return self._long(
            channel, "executions/status", {"items": items}, "NodeStatusRequestV2", "NodeStatusResultV2"
        )

    def long_receipt(self, channel, reference):
        return self._long(channel, "executions/receipt", reference, "ExecutionRef", "NodeStopReportV2")

    def long_terminal_frame(self, channel, request):
        return self._long(
            channel,
            "terminals/frame",
            request,
            "NodeTerminalInputV2",
            "NodeTerminalResult",
            timeout=3,
        )

    def _request(
        self,
        channel,
        permit,
        path,
        response_contract,
        *,
        timeout=None,
        include_peer_certificate=False,
        expected_status=200,
        refusals=None,
    ):
        body = json.dumps(permit, separators=(",", ":"), allow_nan=False).encode()
        if len(body) > 2 * 1024 * 1024:
            raise DomainError("NODE-0031", "Permit exceeds limit", 422)
        host, port = endpoint_parts(channel.endpoint)
        timeout = self.timeout if timeout is None else min(timeout, self.timeout)
        conn = OneConnection(host, port, context=self.context, timeout=timeout)
        deadline = monotonic() + timeout
        wire_socket = [None]
        response = None

        def abort():
            sock = wire_socket[0] or conn.sock
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                conn.close()

        timer = Timer(timeout, abort)
        timer.daemon = True
        timer.start()
        try:
            conn.connect()  # CA, hostname, EKU and TLS version before sending bytes.
            wire_socket[0] = conn.sock
            if conn.sock is None or monotonic() >= deadline:
                raise DomainError("NODE-0030", "Node delivery deadline exceeded", 503)
            peer_certificate = conn.sock.getpeercert(binary_form=True)
            fingerprint, _ = certificate_identity(
                peer_certificate,
                NodePrincipal(channel.tenant_id, channel.node_id),
                channel.recovery_epoch,
            )
            if fingerprint != channel.certificate_sha256 or monotonic() >= deadline:
                raise DomainError("NODE-0032", "Pinned Node certificate rejected", 403)
            conn.sock.settimeout(max(0.001, deadline - monotonic()))
            conn.request(
                "POST",
                path,
                body,
                {"Content-Type": "application/json", "Connection": "close"},
            )
            response = conn.getresponse()
            if response.status == 429 and path in {
                "/v1/heartbeats",
                "/v1/snapshots",
                "/v1/storage/sample",
            }:
                raise DomainError(
                    "NODE-0050", "Node observation capacity reached", 503, retryable=True
                )
            if path == "/v2/executions/checkpoint" and response.status == 404:
                return None
            if path in {"/v1/terminals/frame", "/v2/terminals/frame"} and response.status in (401, 403, 410):
                raise DomainError("AUTH-0070", "Terminal access refused or expired", 403)
            if refusals and response.status in refusals:
                raise DomainError(*refusals[response.status])
            if (
                response.status != expected_status
                or response.getheader("Content-Type", "").split(";")[0] != "application/json"
            ):
                raise DomainError(
                    "NODE-0030",
                    "Node delivery unconfirmed; observe the same command",
                    503,
                )
            raw = response.read(1048577)
            if len(raw) > 1048576 or monotonic() >= deadline:
                raise DomainError("NODE-0035", "Node response exceeds bounds", 502)
            result = strict_json(raw)
            validate_contract(response_contract, result)
            return (result, peer_certificate) if include_peer_certificate else result
        except (OSError, ValueError, ssl.SSLError, http.client.HTTPException):
            raise DomainError(
                "NODE-0030", "Node delivery unconfirmed; observe the same command", 503
            ) from None
        finally:
            timer.cancel()
            if response is not None:
                response.close()
            conn.close()


class NodeDelivery:
    def __init__(self, database, client, *, authority=None):
        from .long_runs import LongRunDelivery

        self.db = database
        self.client = client
        self.channels = NodeChannels(database)
        self.receipts = NodeReceiptStore(database)
        self.long_runs = LongRunDelivery(
            database, client, self.channels, self.receipts, authority=authority
        )

    def _quarantine_gpu_node(self, node, claim, allocation, error):
        """Retain every lease and quarantine the Node after uncertain GPU cleanup."""

        from .runs import event

        reason_code = error.code if isinstance(error, DomainError) else "SYS-0001"
        with self.db.transaction(node.tenant_id) as conn:
            current = conn.execute(
                "SELECT status FROM inv.nodes WHERE node_id=%s FOR UPDATE",
                (node.node_id,),
            ).fetchone()
            if not current:
                raise DomainError("NODE-0033", "GPU Node identity is unavailable", 409)
            conn.execute(
                "UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s",
                (node.node_id,),
            )
            event(
                conn,
                node.tenant_id,
                claim["runId"],
                "inv.gpu.cleanup_quarantined",
                {
                    "resourceId": allocation["resourceId"],
                    "leaseId": allocation["leaseId"],
                    "observationDigest": allocation["observationDigest"],
                    "reasonCode": reason_code,
                },
            )

    def deliver(self, node, permit, *, observation_only=False, cancel_only=False):
        permit = deepcopy(permit)
        validate_contract("SignedNodePermit", permit)
        try:
            payload = strict_json(base64.b64decode(permit["payload"], validate=True))
        except ValueError:
            raise DomainError("NODE-0031", "Invalid signed permit", 422) from None
        validate_contract("NodeExecutionPermit", payload)
        claim = payload["claim"]
        if (
            claim["tenantId"] != node.tenant_id
            or claim["nodeId"] != node.node_id
            or claim["recoveryEpoch"] != self.db.recovery_epoch
        ):
            raise DomainError("NODE-0032", "Permit Node identity differs", 403)
        try:
            channel = self.channels.snapshot(node, observation_only=observation_only or cancel_only)
        except DomainError as error:
            # Only this pre-I/O boundary proves no execute request was sent.
            # The queue still obtains a durable cancel tombstone before release.
            if not observation_only and not cancel_only:
                error.not_sent = True
            raise
        gpu_allocation = payload["launch"].get("gpuAllocation")
        try:
            result = self.client.exchange(
                channel,
                permit,
                observation_only=observation_only,
                **({"cancel_only": True} if cancel_only else {}),
            )
            receipt = result["receipt"]
            bound_receipt(receipt, permit)
            self.receipts.record(node, receipt, channel=channel)
            return result
        except Exception as error:
            if gpu_allocation is not None and not observation_only:
                self._quarantine_gpu_node(node, claim, gpu_allocation, error)
            raise
