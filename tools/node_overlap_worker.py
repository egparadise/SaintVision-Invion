"""Host-side recovery fence. Mutating callers hold the host publication lock throughout."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
import time

import peer_policy_phase as phase
from node_overlap_authorization import authorized, attempt_record_sha256, check_time, utc, verify_host
from node_transition_approval import TRUST, digest, require, secure


class PublicationFence:
    def __init__(self, args, worker):
        self.root = secure(args.worker_root)
        self.worker = worker
        self.raw = worker._regular(secure(args.recovery_grant))
        self.signature = worker._regular(secure(args.recovery_signature))
        self.grant, _ = authorized(self.raw,self.signature,TRUST)
        self.record = attempt_record_sha256(self.raw, self.signature)
        self.home = self.root/"overlap-recovery"
        self.folder = self.home/("ATTEMPT-"+self.grant["attemptId"])
        self.head = self.home/(self.grant["proposalSha256"]+".head")
        self.clock = self.home/"last-clock.json"
        self.active = self.home/"active.json"
        if datetime.now(timezone.utc) >= utc(self.grant["expiresAt"]):
            # Persist an observed expiry even when ordinary host verification
            # would reject before the live preflight.
            self.worker._owned_directory(self.home)
            self.time()
        manifest = worker._regular(args.bundle/"rotation.json")
        journal = phase.strict(worker._history_bytes(self.root/"leaf-rotation.json"))
        nonce = secrets.token_hex(32)
        from node_fixed_host import observe
        floor = observe(self.root, nonce)
        self.grant = verify_host(self.raw, self.signature, manifest_raw=manifest,
                                 commit_raw=worker._regular(args.commit_receipt), journal=journal, floor=floor,
                                 node_certificate=worker._regular(args.bundle/"node-cert.pem"),
                                 control_certificate=worker._regular(args.bundle/"control-cert.pem"))

        self.needs_restart = floor["peerPolicyVersion"] == phase.strict(manifest)["overlapPeerPolicyVersion"]
        if self.needs_restart:
            import node_fixed_runtime as runtime
            runtime.require_idle_adoption(self.root)
        self.worker._owned_directory(self.home)
        self.time()
        if not args.fence_only:
            from cryptography import x509
            from node_overlap_authorization import IDLE_DOMAIN, uuid_text
            from node_overlap_recovery import canonical
            from node_transition_approval import HEX
            require(args.idle_proof is not None, "live CP idle confirmation required")
            proof = phase.strict(worker._regular(secure(args.idle_proof)))
            body = proof["body"]
            cert = x509.load_pem_x509_certificate(worker._regular(args.bundle/"control-cert.pem"))
            cert.public_key().verify(bytes.fromhex(proof["signature"]),IDLE_DOMAIN+canonical(body))
            require(set(body)=={"grant","gateVersion","approval","nonce","issuedAt"} and
                    body["grant"]==digest(self.raw) and HEX.fullmatch(body["nonce"]) and
                    type(body["gateVersion"]) is int and body["gateVersion"]>0 and uuid_text(body["approval"]),
                    "invalid CP idle confirmation")
            self.issued = utc(body["issuedAt"])
            self.check_idle()
            used = self.folder/("idle-"+body["nonce"]+".use")
            require(self.folder.is_dir() and not used.exists(), "idle confirmation already used or not fenced")
            worker._immutable(used,canonical(body),publish=True)

    def check_idle(self):
        require(timedelta(seconds=-2) <= self.time()-self.issued < timedelta(seconds=20),
                "stale CP idle confirmation")

    def restart(self, root, *, check):
        import node_fixed_runtime as runtime
        require(self.needs_restart and root==self.root,"unapproved recovery restart")
        runtime.require_idle_adoption(root)
        self.check_idle()
        runtime.restart(root,check=check)

    def time(self):
        wall = datetime.now(timezone.utc)
        boot = Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()
        elapsed = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if self.clock.exists():
            last = phase.strict(self.worker._history_bytes(self.clock))
            old = utc(last["wall"])
            require(wall >= old, "worker clock regressed")
            if last["boot"] == boot:
                require(elapsed >= last["elapsed"], "worker elapsed time regressed")
                lower = utc(last["effective"]) + timedelta(microseconds=(elapsed-last["elapsed"])//1000)
            else:
                lower = utc(last["effective"])
            effective = max(wall,lower)
        else:
            effective = wall
        self.worker._atomic(self.clock, phase.canonical(dict(boot=boot,elapsed=elapsed,wall=wall.isoformat(),
                                                            effective=effective.isoformat())))
        check_time(self.grant, utc(self.grant["certificateNotAfter"]), effective)
        return effective

    def accept(self, *, register):
        self.worker._owned_directory(self.home)
        self.time()
        if self.active.exists():
            active = phase.strict(self.worker._history_bytes(self.active))
            require(active["proposal"] == self.grant["proposalSha256"] or
                    (self.home/("ATTEMPT-"+active["attemptId"])/"completed.json").is_file(),
                    "different publication is unresolved")
        previous = self.grant["supersedes"]
        current = phase.strict(self.worker._history_bytes(self.head)) if self.head.exists() else None
        expected = dict(attemptId=self.grant["attemptId"], recordSha256=self.record)
        if current != expected:
            require(register, "worker has not fenced this attempt")
            if previous is None:
                require(current is None, "a different recovery attempt owns the proposal")
            else:
                require(current == {k:previous[k] for k in ("attemptId","recordSha256")},
                        "worker predecessor differs")
                old = self.home/("ATTEMPT-"+current["attemptId"])
                prior = phase.strict(self.worker._history_bytes(old/"grant.json"))
                require(prior["supersedes"] is None and utc(prior["expiresAt"]) <= self.time()
                        and not (old/"completed.json").exists(), "worker predecessor is live or terminal")
            self.worker._owned_directory(self.folder)
            self.worker._immutable(self.folder/"grant.json",self.raw,publish=True)
            self.worker._immutable(self.folder/"signature.json",self.signature,publish=True)
            self.worker._immutable(self.folder/"boot",Path("/proc/sys/kernel/random/boot_id").read_bytes(),publish=True)
            self.worker._atomic(self.head, phase.canonical(expected))
        self.worker._atomic(self.active, phase.canonical(dict(proposal=self.grant["proposalSha256"],
                                                             attemptId=self.grant["attemptId"])))
        self.check()

    def check(self):
        require(self.worker._history_bytes(self.folder/"boot") == Path("/proc/sys/kernel/random/boot_id").read_bytes(),
                "worker rebooted since authorization")
        self.time()
        require(phase.strict(self.worker._history_bytes(self.head)) ==
                dict(attemptId=self.grant["attemptId"],recordSha256=self.record),
                "recovery was superseded on this worker")

    def complete(self, archive):
        self.check()
        result = dict(attemptId=self.grant["attemptId"],grantSha256=digest(self.raw),archiveSHA256=archive,
                      proposalDigest=self.grant["proposalSha256"])
        self.worker._immutable(self.folder/"completed.json",phase.canonical(result),publish=True)
        return result
