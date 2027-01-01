"""Manual local model runs. All external reads precede the atomic write."""
import asyncio
from contextvars import ContextVar
from decimal import Decimal
from functools import partial
import json
from threading import Event
from time import monotonic
from weakref import WeakValueDictionary

import anyio
from starlette.concurrency import run_in_threadpool

from .approvals import ApprovalStore
from .business_auth import LockedMembership
from .contracts import schema_checks, validate_contract
from .db import AdmissionConnections, BoundDatabase
from .errors import DomainError
from .ids import new_id
from .model_locality import _capture
from .model_manifest import rejected
from .model_view import _validate_identity
from .model_runtime import ModelRuntimeStore, bound_input, manifest
from .observation import NodeObservation
from .scheduler import Request
from .runs import RunStore
from .tooling import ToolGateway


_sessions = ContextVar("model_sessions", default=None)


class ResourceObservations:
    """One in-flight probe per app, loop, tenant, epoch and node. No result cache."""

    def __init__(self, db):
        self.db = db
        self.pending = {}
        self.projects = WeakValueDictionary()
        self.readers = WeakValueDictionary()
        self.windows = WeakValueDictionary()
        self.checks = WeakValueDictionary()
        self.connections = {}
        self.reads = {}
        self.files = WeakValueDictionary()
        self.waiters = {}
        self.interest = {}

    @staticmethod
    def unavailable():
        return DomainError("NODE-0050", "Node observation capacity reached", 503, True)

    async def _probe(self, runtime, deadline):
        observer = NodeObservation(self.db, runtime.client)
        busy = iter((0.05, 0.10, 0.20, 0.40))
        superseded = iter((0.01, 0.02))
        while monotonic() < deadline:
            try:
                # A fresh nonce, pinned channel and timestamp check on every attempt.
                await asyncio.to_thread(observer.poll_resources, runtime.node, deadline=deadline)
                return
            except DomainError as exc:
                if exc.code != "NODE-0050" or not exc.retryable or exc.status not in (409, 503):
                    raise
                delay = next(busy if exc.status == 503 else superseded, None)
                if delay is None or monotonic() + delay >= deadline:
                    break
                await asyncio.sleep(delay)
        raise self.unavailable()

    def _key(self, node):
        return asyncio.get_running_loop(), node.tenant_id, self.db.recovery_epoch, node.node_id

    def _join(self, runtime, deadline):
        key = self._key(runtime.node)
        task = self.pending.get(key)
        if task is None or task.done():
            task = asyncio.create_task(self._probe(runtime, deadline))
            self.pending[key] = task

            def finished(done):
                if self.pending.get(key) is done:
                    del self.pending[key]
                if not done.cancelled():
                    done.exception()  # A disconnected caller may have been the last waiter.

            task.add_done_callback(finished)
        return task

    async def measure(self, runtimes, disconnected):
        # Use the Workspace observation budget and the configured TLS ceiling.
        deadline = monotonic() + min(3.0, *(r.client.timeout for r in runtimes))
        tasks = {self._join(runtime, deadline) for runtime in runtimes}
        await self.wait_for_probes(tasks, disconnected, deadline)

    async def wait_for_probes(self, tasks, disconnected, deadline):
        while tasks:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise self.unavailable()
            # asyncio.wait does not cancel another caller's observation on disconnect.
            done, tasks = await asyncio.wait(tasks, timeout=min(remaining, 0.05),
                                             return_when=asyncio.FIRST_COMPLETED)
            if await disconnected():
                raise DomainError("NODE-0050", "Observation caller disconnected", 503, True)
            for task in done:
                task.result()
        if monotonic() >= deadline:
            raise self.unavailable()


class ModelRuns:
    def __init__(self, retry, workspace):
        self.retry, self.workspace = retry, workspace
        self.db, self.auth = retry.db, retry.auth
        self.verifier = retry.locality.verifier

    def _prior(self, conn, principal, project, op, key, payload):
        self.auth._grant(conn, project, principal.subject_id, "can_request")
        return self.auth._ledger(conn, principal, project, op, key, payload)

    def _read(self, principal, project, model, version, node):
        frozen = {}
        observed = self.retry.locality.observe(
            principal, project, model, version, frozen_by_node=frozen
        )
        if node and node not in observed.verified_nodes:
            rejected()
        return observed, frozen

    def eligibility(self, principal, project, parent, node):
        validate_contract("RunId", parent)
        if node is not None:
            validate_contract("NodeId", node)
        try:
            with self.db.transaction(principal.tenant_id) as conn:
                self.auth._grant(conn, project, principal.subject_id, "can_request")
                binding = self.retry._scope(conn, principal, project, parent)[3]
            if node:
                self.workspace.runtime.for_workload({"targetNodeId": node})
            self._read(principal, project, binding["model_id"], binding["model_version"], node)
        except DomainError as exc:
            if exc.code.startswith("AUTH-") or exc.code == "RES-0004":
                raise
            return {"eligible": False, "reason": exc.code}
        return {"eligible": True, "reason": None}

    async def prepare(self, principal, project, data, key, observations, disconnected):
        scope = (asyncio.get_running_loop(), principal.tenant_id, project)
        checks = observations.checks.setdefault(scope, set())
        group = observations.connections.setdefault(scope, AdmissionConnections())
        group.active += 1
        current = _sessions.set(group)
        token = schema_checks.set(checks)
        try:
            return await self._prepare(principal, project, data, key, observations, disconnected)
        finally:
            schema_checks.reset(token)
            _sessions.reset(current)
            group.active -= 1
            if not group.active:
                del observations.connections[scope]
                group.close()

    async def _prepare(self, principal, project, data, key, observations, disconnected):
        loop = asyncio.get_running_loop()
        scope = (loop, principal.tenant_id, project)
        # Bound concurrent manifest reads before they consume all HTTP workers
        # and PostgreSQL connections. The caller has a five-second HTTP budget.
        started = monotonic()
        request_deadline = started + 5.0
        readers = observations.readers.setdefault(scope, asyncio.Semaphore(4))
        try:
            await asyncio.wait_for(readers.acquire(), timeout=3.0)
        except asyncio.TimeoutError:
            raise DomainError("RES-0007", "Model preflight capacity reached", 503, True) from None
        try:
            pending = await run_in_threadpool(self._preflight, principal, project, data, key)
        finally:
            readers.release()
        if isinstance(pending, dict):
            return pending
        if callable(pending):
            runtimes, commit = await pending(observations, request_deadline)
        else:
            runtimes, commit = pending
        # Release observation permits as a group when the shared measurement
        # completes. A slow writer must not serialize the next live probes.
        # A different candidate set must not wait behind a silent node.
        pool = tuple(runtime.node.node_id for runtime in runtimes)
        window = observations.windows.setdefault((scope, pool), asyncio.Semaphore(24))
        # Followers of an already active full pool do not request new probes.
        # Reserve a permit only for a request that can start measurements.
        running = {observations.pending.get(observations._key(r.node)) for r in runtimes}
        follower = bool(running) and all(task is not None and not task.done() for task in running)
        if not follower:
            try:
                await asyncio.wait_for(window.acquire(), timeout=started + 3.0 - monotonic())
            except asyncio.TimeoutError:
                raise DomainError("RES-0007", "Model observation window full", 503, True) from None
        try:
            deadline = min(request_deadline, monotonic() + 3.0)
            if await disconnected() or monotonic() >= deadline:
                raise DomainError("RES-0007", "Model admission interrupted", 503, True)
            measurement = (observations.wait_for_probes(running, disconnected, deadline) if follower
                           else observations.measure(runtimes, disconnected))
            await asyncio.wait_for(measurement, timeout=deadline - monotonic())
        except asyncio.TimeoutError:
            raise observations.unavailable() from None
        finally:
            if not follower:
                window.release()
        return await self._admit(scope, observations, commit, disconnected, deadline)

    async def _admit(self, scope, observations, commit, disconnected, deadline):
        # The DB already serializes placement on this project. Queue before
        # opening its transaction, without occupying a worker or a DB lock.
        # One transaction can connect and validate its requester while the
        # previous writer finishes. PostgreSQL remains the placement authority.
        lock = observations.projects.setdefault(scope, asyncio.Semaphore(2))
        try:
            await asyncio.wait_for(lock.acquire(), timeout=deadline - monotonic())
        except asyncio.TimeoutError:
            raise DomainError("RES-0007", "Model placement capacity reached", 503, True) from None
        try:
            # Borrow exactly one default pool token with a deadline. Never
            # time out or abandon a transaction once its worker has entered.
            slots = anyio.to_thread.current_default_thread_limiter()
            try:
                with anyio.fail_after(max(0, deadline - monotonic())):
                    await slots.acquire()
            except TimeoutError:
                raise DomainError("RES-0007", "Model worker capacity reached", 503, True) from None
            try:
                if await disconnected() or monotonic() >= deadline:
                    raise DomainError("RES-0007", "Model admission interrupted", 503, True)
                # The default token is already held above. Do not borrow it twice.
                return await anyio.to_thread.run_sync(commit, deadline, limiter=anyio.CapacityLimiter(1))
            finally:
                slots.release()
        finally:
            lock.release()

    def _preflight(self, principal, project, data, key):
        op = "model.run.prepare"
        if not isinstance(data, dict) or set(data) - {"nodeIds", "registryVersionId"} not in (
            {"modelId", "modelVersion", "workload"}, {"parentRunId", "workload"}
        ):
            raise DomainError("VAL-0003", "Model or failed parent required", 422)
        workload = data["workload"]
        validate_contract("WorkloadSpec", workload)
        node = workload.get("targetNodeId")
        if "targetNodeId" in workload and "nodeIds" in data:
            raise DomainError("VAL-0003", "Specify one target or a candidate pool", 422)
        root = self.workspace.runtime
        if "nodeIds" in data:
            nodes = data["nodeIds"]
        elif node:
            nodes = [node]
        else:
            # Configured runtimes share a pool that already includes the default.
            nodes = list(dict.fromkeys((root.node.node_id, *root.destinations)))
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 32:
            raise DomainError("VAL-0003", "Bounded model node pool required", 422)
        for candidate in nodes:
            validate_contract("NodeId", candidate)
        if len(set(nodes)) != len(nodes):
            raise DomainError("VAL-0003", "Unique nodes required", 422)
        if workload["projectId"] != project or workload["tenantId"] != principal.tenant_id:
            raise DomainError("AUTH-0011", "Model scope differs", 403)
        parent = data.get("parentRunId")
        if "parentRunId" in data:
            validate_contract("RunId", parent)
        elif not all(isinstance(data[k], str) and 0 < len(data[k]) <= 200
                     and chr(0) not in data[k] for k in ("modelId", "modelVersion")):
            raise DomainError("VAL-0003", "Model identity required", 422)
        with self.db.transaction(principal.tenant_id, admission=_sessions.get()) as conn:
            conn = LockedMembership(conn)
            prior = self._prior(conn, principal, project, op, key, data)
            if prior is not None:
                return prior
            if parent:
                captured = self.retry._scope(conn, principal, project, parent)
                model, version = captured[3]["model_id"], captured[3]["model_version"]
            else:
                model, version = data["modelId"], data["modelVersion"]
                _validate_identity(model, version)
            targets = {}
            members = conn.execute(
                "SELECT node_id FROM inv.project_nodes WHERE project_id=%s AND node_id=ANY(%s) AND enabled",
                (project, nodes),
            ).fetchall()
            if {r["node_id"] for r in members} != set(nodes):
                raise DomainError("AUTH-0030", "Project Node membership unavailable", 403)
            for candidate in sorted(nodes):
                runtime = root.for_workload({"targetNodeId": candidate})
                if runtime.node.node_id != candidate:
                    raise DomainError("AUTH-0030", "Project Node membership unavailable", 403)
                runtime.policy(principal, workload, for_approval=True)
                targets[candidate] = runtime
        return partial(self._verified, principal, project, model, version, node, targets,
                       data, key, op, captured if parent else None)

    async def _verified(self, principal, project, model, version, node, targets, data, key, op,
                        captured, observations, deadline):
        # Every caller has its own grant and membership checks above and at commit.
        # Share only an in-progress read, never completed bytes or an older epoch.
        scope = (asyncio.get_running_loop(), self.db.recovery_epoch, principal.tenant_id,
                 project, principal.subject_id, model, version)
        task = observations.reads.get(scope)
        if task is None or task.done():
            project_scope = (scope[0], principal.tenant_id, project)
            slots = observations.files.setdefault(project_scope, asyncio.Semaphore(4))

            interested = Event()

            def guarded():
                if not interested.is_set():
                    return None
                if monotonic() >= deadline:
                    raise DomainError("RES-0007", "Model verification expired", 503, True)
                return self._read(principal, project, model, version, None)

            async def read():
                # Only the owner consumes a file slot. Cancellation of the last
                # waiter must not release it while physical I/O is still active.
                await asyncio.wait_for(slots.acquire(), deadline - monotonic())
                try:
                    if not observations.waiters.get(asyncio.current_task()):
                        return None
                    return await run_in_threadpool(guarded)
                finally:
                    slots.release()

            task = asyncio.create_task(read())
            observations.reads[scope] = task
            observations.interest[task] = interested

            def finished(done):
                observations.interest.pop(done, None)
                if observations.reads.get(scope) is done:
                    del observations.reads[scope]
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(finished)
        observations.interest[task].set()
        observations.waiters[task] = observations.waiters.get(task, 0) + 1
        try:
            result = await asyncio.wait_for(asyncio.shield(task), deadline - monotonic())
            if result is None:
                raise DomainError("RES-0007", "Model verification interrupted", 503, True)
            observed, verified = result
        except asyncio.TimeoutError:
            raise DomainError("RES-0007", "Model verification expired", 503, True) from None
        finally:
            observations.waiters[task] -= 1
            if not observations.waiters[task]:
                del observations.waiters[task]
                if task in observations.interest:
                    observations.interest[task].clear()
        pool = sorted(set(targets).intersection(observed.verified_nodes))
        if not pool:
            rejected()
        return [targets[n] for n in pool], partial(
            self._commit, principal, project, data, key, op, targets, pool, observed,
            verified, captured,
        )

    def _commit(self, principal, project, data, key, op, targets, pool, observed, verified, captured, deadline):
        parent, workload = data.get("parentRunId"), data["workload"]
        resources = workload["resources"]
        request = Request(resources["cpuMillis"], resources["memoryBytes"],
                          required_bytes=observed.total_bytes, max_host_load=Decimal(1))
        if monotonic() >= deadline:
            raise DomainError("RES-0007", "Model admission expired", 503, True)
        staged = {}
        proposed = None
        if not parent and "registryVersionId" not in data and self.db.registry_binding_policy is None:
            # The scheduler still chooses the node under its existing project lock.
            # Stage local images before locking. All sandbox profiles were
            # checked at preflight. Issue the approval policy only for the
            # actual selection, using the exact validated frozen workload.
            proposed = new_id("run")
            body = json.loads(observed.manifest_json)
            for candidate in pool:
                subset = {**body, "replicas": [r for r in body["replicas"] if r["nodeId"] == candidate]}
                binding = {"node_id": candidate, "manifest_sha256": observed.manifest_hash}
                locations, (digest, chunks) = verified[candidate]
                image = ModelRuntimeStore._encode(proposed, workload, binding, subset, locations,
                                                  (), None, digest, chunks)
                staged[candidate] = (*image, subset, locations)
        if monotonic() >= deadline:
            raise DomainError("RES-0007", "Model admission expired", 503, True)
        with self.db.transaction(principal.tenant_id, admission=_sessions.get()) as conn:
            if monotonic() >= deadline:
                raise DomainError("RES-0007", "Model admission expired", 503, True)
            conn = LockedMembership(conn)
            prior = self._prior(conn, principal, project, op, key, data)
            if prior is not None:
                return prior
            args = (request, "local:" + key, "model-local:1", pool, 300, observed)
            if parent:
                if self.retry._scope(conn, principal, project, parent) != captured:
                    raise DomainError("MODEL-0007", "Parent authority changed", 409)
                child = self.retry._reserve(conn, principal, project, captured, parent, *args)
                run, reservation = child["run"], child["reservation"]
            else:
                run, reservation = self.retry.reserve_run(conn, principal, project, *args, run_id=proposed)
            node = reservation["placement"]["nodeId"]
            runtime = targets[node]
            bound = BoundDatabase(self.db, principal.tenant_id, conn)
            proofs = {r["leaseId"]: r["fencingToken"] for r in reservation["leases"]}
            run_id = run["runId"]
            frozen = ModelRuntimeStore(bound, self.verifier).prepare(
                principal, project, run_id, workload, proofs, key=run_id, _verified=verified[node],
                registry_version_id=data.get("registryVersionId"),
                _staged=staged.get(node)
            )["workload"]
            policy = runtime.policy(principal, frozen, for_approval=True)
            approval = ApprovalStore(bound).request(
                principal, run_id, frozen, policy.decision, policy_version=policy.version,
                expected_version=run["version"], key=run_id
            )
            run = RunStore(bound).get(principal.tenant_id, run_id)
            result = dict(run=run, approval=approval, generation=captured[2] if parent else 1,
                          nodeId=node, snapshotId=reservation["placement"]["snapshotId"],
                          leases=reservation["leases"])
            return self.auth._save(conn, project, op, key, result)

    def enqueue(self, principal, project, run_id, data, key):
        validate_contract("RunId", run_id)
        if not isinstance(data, dict) or set(data) != {"approvalId"}:
            raise DomainError("VAL-0003", "Model approval required", 422)
        approval = data["approvalId"]
        validate_contract("ApprovalId", approval)
        op, payload = "model.run.enqueue", dict(runId=run_id, approvalId=approval)
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._prior(conn, principal, project, op, key, payload)
            if prior is not None:
                return prior
            row = conn.execute(
                """SELECT m.workload FROM inv.model_runtime_inputs m
                   JOIN inv.approval_requests a USING(project_id,run_id,requester_id)
                   WHERE m.project_id=%s AND m.run_id=%s AND m.requester_id=%s
                     AND a.approval_id=%s AND ((a.approval_mode='independent-two' AND a.required_approvals=2)
                       OR (a.approval_mode='single-operator' AND a.required_approvals=1))""",
                (project, run_id, principal.subject_id, approval)
            ).fetchone()
            if not row:
                raise DomainError("AUTH-0011", "Model approval scope differs", 403)
            workload = row["workload"]
            binding = bound_input(conn, project, run_id)
            body = manifest(conn, binding)
            runtime = self.workspace.runtime.for_workload(workload)
            self.workspace._node_membership(conn, project, runtime=runtime)
        from .model_replica import (capture_replica_channels, verify_replica_channels,
                                    recheck_replica_channels)

        capabilities = runtime.observe()
        policy = runtime.policy(principal, workload)
        with self.db.transaction(principal.tenant_id) as conn:
            locations = _capture(conn, self.db, principal, project, body)
            channels = capture_replica_channels(conn, self.verifier, self.db, locations)
        self.verifier.verify(body, locations)
        verify_replica_channels(self.verifier, principal, project, run_id, locations, channels)
        proofs = {r["leaseId"]: r["fencingToken"] for r in binding["input"]["leases"]}
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._prior(conn, principal, project, op, key, payload)
            if prior is not None:
                return prior
            bound = BoundDatabase(self.db, principal.tenant_id, conn)
            recheck_replica_channels(conn, channels)
            command = ApprovalStore(bound).dispatch(principal, project, approval, workload,
                                                     key="model:" + run_id)
            ToolGateway(bound, runtime.profile).claim(
                runtime.node, command, workload, proofs, policy=policy,
                runtime=capabilities, queue_signing_key=runtime.signing_key
            )
            result = dict(runId=run_id, commandId=command["commandId"], accepted=True)
            return self.auth._save(conn, project, op, key, result)
