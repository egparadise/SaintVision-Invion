"""Disposable GitHub Linux only, never accepts operator endpoints or persistent keys."""

from base64 import b64encode
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import psycopg
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from node_transition_approval import TRUST, digest
from node_founding_approval import canonical
from lan_pki import pem, private_pem
from node_writer_window import PURPOSE


def command(*args, env=None):
    proc = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=100)
    if proc.returncode:
        import re
        if str(args[1]) == "tools/pc3_restore.py":
            print("Check location",re.findall(rb"[a-z_]+:[0-9]+",proc.stderr))
            print("Check stage",re.findall(rb"[A-Za-z]+(?:Error|Refused)|role plan|data mismatch|role mismatch|security inventory|profile mismatch|operator|archive pin|epoch mismatch|restore failed|PG16 tools",proc.stderr))
        raise RuntimeError(
            (
                str(args[0]),
                str(args[1]),
                str(args[2]) if len(args) > 2 and str(args[1]).startswith("tools/") else "container",
                proc.returncode,
            )
        )
    return proc.stdout.strip()


def tool(name, *args):
    env = os.environ.copy()
    env.pop("INV_TEST_ADMIN_DSN", None)
    return command(sys.executable, "tools/" + name + ".py", *args, env=env)


def docker(*args, env=None):
    return command("/usr/bin/docker", *args, env=env).decode()


def hosted():
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("INV_INITIAL_WINDOW") not in ("0", "1")
        or os.geteuid() != 0
        or TRUST.exists()
        or TRUST.is_symlink()
    ):
        raise RuntimeError("requires a new disposable GitHub runner")


def reserve():
    hosted()
    TRUST.mkdir(mode=0o700, parents=True)
    return TRUST


class Linux:
    def __init__(self, r, state, keys, root, issuer, ids, hosts, servers):
        self.r, self.state, self.keys, self.root, self.issuer = r, state, keys, root, issuer
        self.ids, self.hosts, self.servers = ids, hosts, servers
        self.public = r.tmp / "public"
        self.public.mkdir()
        self.evidence = r.tmp / "evidence"

        self.node_image = docker("image", "inspect", "--format", "{{.Id}}", "founding-node:trial")
        self.executable = Path("/root/founding-bin/inv-node").read_bytes()
        if os.environ["INV_INITIAL_WINDOW"] == "1":
            self.job_image = docker("image", "inspect", "--format", "{{.Id}}", "founding-probe:trial")
        self.csrs = {}
        from cryptography import x509

        for slot in ["control", *ids]:
            cn = "control-plane" if slot == "control" else ids[slot]
            name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn)])
            self.csrs[slot] = (
                x509.CertificateSigningRequestBuilder()
                .subject_name(name)
                .sign(keys[slot], None)
                .public_bytes(Encoding.PEM)
            )
        self.dsn = state / "admin.dsn"
        self.initial = os.environ.get("INV_INITIAL_WINDOW") == "1"
        self.count = 0
        self.configs,self.workers,self.live={},{},{}

    def deploy(self):
        r = self.r
        volume = docker("volume", "create")
        folder = Path(docker("volume", "inspect", "--format", "{{.Mountpoint}}", volume))
        config = dict(
            identity=dict(
                tenant_id=r.tenant,
                issuer=r.jwt.issuer,
                audience=r.jwt.audience,
                client_ids=["synthetic-web"],
                jwks_file="/run/saintvision/jwks.json",
            ),
            allowedOrigins=["https://web.invalid"],
            approvalLogin=dict(
                portalOrigin="https://web.invalid", receiptKeyFile="/run/saintvision/product.pem"
            ),
        )
        for name, data in (
            ("api.json", canonical(config)),
            ("jwks.json", r.jwt.path.read_bytes()),
            ("product.pem", private_pem(r.product)),
        ):
            r.put(folder / name, data)
            os.chown(folder / name, 65532, 65532)
        os.chown(folder, 65532, 65532)
        folder.chmod(0o700)
        env = dict(
            os.environ,
            INV_RUNTIME_DSN=psycopg.conninfo.make_conninfo(
                r.runtime, host="saintvision-postgres", port=5432
            ),
            INV_RECOVERY_EPOCH=r.epoch,
        )
        docker(
            "run",
            "-d",
            "--name",
            "saintvision-control-plane",
            "--network",
            "founding",
            "--publish",
            "127.0.0.1:8080:8080",
            "--mount",
            f"type=volume,source={volume},target=/run/saintvision,readonly",
            "-e",
            "INV_API_CONFIG=/run/saintvision/api.json",
            "-e",
            "INV_RUNTIME_DSN",
            "-e",
            "INV_RECOVERY_EPOCH",
            "founding-api:trial",
            env=env,
        )
        if self.initial:
            with httpx.Client(base_url="http://127.0.0.1:8080",trust_env=False,timeout=2) as api:
                for _ in range(100):
                    try:
                        if api.get("/healthz").json().get("version"):
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(.2)
                else:
                    raise RuntimeError("normal API failed startup")
        else:
            docker("stop", "saintvision-control-plane")
        for name in ("saintvision-worker", "saintvision-observer"):
            docker(
                "run", "--name", name, "--network", "none", "founding-api:trial", "python", "-c", "pass"
            )

    def capture(self):
        r = self.r
        out = r.tmp / ("stop-" + str(self.count))
        self.count += 1
        out.mkdir(mode=0o700)
        tool(
            "node_writer_evidence", "capture", "--state", self.state, "--tenant", r.tenant, "--out", out
        )
        raw = (out / "stopped.json").read_bytes()
        r.put(r.window / "stopped.json", raw)
        r.put(r.window / "stopped.sig", r.operator.sign(PURPOSE.encode() + b"\0" + raw))
        r.runs += 1
        if self.initial or self.count > 1:
            r.mark("fresh writer inventory and signature")

    @contextmanager
    def api(self, options):
        if self.initial:
            with httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False, timeout=15) as client:
                assert client.get("/healthz").json().get("version")
                yield client
            return
        path = self.r.tmp / (options["purpose"] + ".json")
        args=("node_approval_server","target","--approval",self.input_approval,"--document",self.input_document,
              "--dsn-file",self.state/"admin.dsn","--out",path)
        assert tool(*args).startswith(b"APPROVAL_TARGET_READY ")
        assert json.loads(path.read_bytes())==options and path.stat().st_mode & 0o777 == 0o600
        try:
            tool(*args)
        except RuntimeError:
            assert json.loads(path.read_bytes())==options
        else:
            raise AssertionError("target overwritten")
        print("TARGET_CLI_OK",options["purpose"],flush=True)
        assert tool("node_approval_server", "start", "--target", path) == b"APPROVAL_ONLY_READY"
        self.r.mark("restricted startup")
        try:
            overlap = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-p",
                    "127.0.0.1:8080:8080",
                    "founding-api:trial",
                    "python",
                    "-c",
                    "pass",
                ],
                capture_output=True,
            )
            assert overlap.returncode != 0
            with httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False, timeout=15) as client:
                assert client.get("/healthz").json() == {"status": "ok", "approvalOnly": True}
                assert client.post("/v1/projects/p/runs", json={}).status_code == 404
                yield client
        finally:
            assert tool("node_approval_server", "stop") == b"APPROVAL_ONLY_STOPPED"
        self.r.mark("restricted shutdown")
        self.capture()

    def node(self, slot, doc, nonce):
        r = self.r
        device = self.ids[slot]
        server = self.servers[slot]
        port = server.server_port
        server.server_close()
        source = TRUST / "founding" / doc["operation"] / "material"
        path = r.tmp / slot
        import node_signed_layout as layout
        path.mkdir(mode=0o755)
        path.chmod(0o755)
        state = path / "state"
        state.mkdir(mode=0o755)
        (state / "journal").mkdir(mode=0o700)
        for directory in (state, state / "journal"):
            os.chown(directory,1000,1000)
        for name, data in (
            ("node-cert.pem", (source / slot / "node-cert.pem").read_bytes()),
            ("node-key.pem", private_pem(self.keys[slot])),
            ("client-ca.pem", (source / "ca.pem").read_bytes()),
            ("peer-policy.json", (source / slot / "peer-policy.json").read_bytes()),
            ("launch-signer.pub", (self.state / "signer.pub").read_bytes()),
        ):
            target = (state if name=="peer-policy.json" else path) / name
            r.put(target, data)
            if name=="node-key.pem":
                os.chown(target,1000,1000)
            else:
                target.chmod(0o644)
        common = [
            "--tenant",
            r.tenant,
            "--node",
            device,
            "--epoch",
            r.epoch,
            "--state",
            "/state/journal",
            "--peer-policy",
            "/state/peer-policy.json",
            "--tls-cert",
            "/config/node-cert.pem",
            "--tls-key",
            "/config/node-key.pem",
        ]
        cid = docker(
            "create", "--user","1000:1000", "--network","bridge",
            "--cpus","0.5","--pids-limit","128","--memory","256m",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--mount",
            f"type=bind,source={state},target=/state",
            "--mount", f"type=bind,source={path},target=/config,readonly",
            "--publish",
            f"{self.hosts[slot]}:{port}:18443",
            self.node_image,
            "--serve",
            *common,
            "--listen",
            "0.0.0.0:18443",
            "--public-key",
            "/config/launch-signer.pub",
            "--client-ca",
            "/config/client-ca.pem",
            "--profile",
            "lan-observe-v1",
            "--image",
            self.node_image,
            "--executable",
            "/inv-node",
        )
        entry, _ = layout.inspect_projection(cid)
        measured = dict(image=entry["Image"], config=entry["Config"], host=entry["HostConfig"], mounts=entry["Mounts"])
        raw = canonical(dict(purpose=layout.PURPOSE, tenant=r.tenant, epoch=r.epoch, node=device,
                             generation=1, expires=doc["expires"], image=self.node_image, configSource=str(path),
                             stateSource=str(state), containerSpec=digest(canonical(measured)), socket=None,
                             cpuArgs=dict(profile="lan-observe-v1",image=self.node_image,executable="/inv-node")))
        for directory, content in (
            ("transition-layout", {"layout.json": raw,"layout.sig":r.operator.sign(layout.DOMAIN+raw)}),
            ("transition-approval", {name:(TRUST/name).read_bytes() for name in ("operator.pub","operator.spki-sha256")}),
        ):
            dest = path/directory
            dest.mkdir()
            os.chown(dest,0,1000)
            dest.chmod(0o750)
            for name,value in content.items():
                r.put(dest/name,value)
                os.chown(dest/name,0,1000)
                (dest/name).chmod(0o440)
        import node_fixed_host as host
        worker = r.tmp / "workers" / slot
        worker.mkdir(parents=True,mode=0o700)
        binding = canonical(dict(purpose=host.PURPOSE,workerRoot=str(worker),node=device,
            tenant=r.tenant,epoch=r.epoch,generation=1,expires=doc["expires"],container=cid,
            configSource=str(path),stateSource=str(state),configObject=host.object_id(path,0),
            stateObject=host.object_id(state,1000),layout=digest(raw),executable=digest(self.executable)))
        r.put(worker/"fixed-host.json",binding)
        r.put(worker/"fixed-host.sig",r.operator.sign(host.PURPOSE.encode()+bytes(1)+binding))
        host.inspect_target(worker)
        docker("start",cid)
        for _ in range(30):
            try:
                raw = docker(
                    "exec",
                    cid,
                    "/inv-node",
                    "--observe-peer-policy-floor",
                    *common,
                    "--fixed-layout-generation","1",
                    "--peer-floor-nonce",
                    nonce,
                )
                self.r.mark(slot + " started and observed")
                return canonical(json.loads(raw))
            except RuntimeError:
                time.sleep(0.25)
        import re
        result = subprocess.run(["docker","logs",cid],capture_output=True)
        print("node diagnosis",docker("inspect","--format","{{.State.Status}}",cid),re.findall(rb"NODE-[0-9]{4}", result.stdout+result.stderr))
        raise RuntimeError("node floor unavailable " + slot)

    def create_fixed(self, slot, doc):
        r = self.r
        device = self.ids[slot]
        server = self.servers[slot]
        port = server.server_port
        server.server_close()
        source = TRUST / "founding" / doc["operation"] / "material"
        from node_layout_endpoint import paths
        if slot=="node5":
            assert docker("volume","create","sv-pc5-fixed")=="sv-pc5-fixed"
        path,worker = paths(slot)
        self.configs[slot],self.workers[slot]=path,worker
        if slot=="node5":
            import pc5_manager
            self.manager_cfg=dict(managerImage=docker("image","inspect","-f","{{.Id}}","layout-manager:trial"))
            command(*pc5_manager.manager(self.manager_cfg,setup=True),"/opt/saintvision/prepare")
            for name in ("operator.pub","operator.spki-sha256"):
                r.put(path.parent/"etc"/TRUST.name/name,(TRUST/name).read_bytes())
        worker.mkdir(mode=0o700,parents=True,exist_ok=True)
        path.mkdir(mode=0o755,exist_ok=True)
        path.chmod(0o755)
        state = path / "state"
        state.mkdir(mode=0o755,exist_ok=True)
        (state / "journal").mkdir(mode=0o700)
        for directory in (state, state / "journal"):
            os.chown(directory,1000,1000)
        for name, data in (
            ("node-cert.pem", (source / slot / "node-cert.pem").read_bytes()),
            ("node-key.pem", private_pem(self.keys[slot])),
            ("client-ca.pem", (source / "ca.pem").read_bytes()),
            ("peer-policy.json", (source / slot / "peer-policy.json").read_bytes()),
            ("launch-signer.pub", (self.state / "signer.pub").read_bytes()),
        ):
            target = (state if name=="peer-policy.json" else path) / name
            r.put(target, data)
            if name=="node-key.pem":
                os.chown(target,1000,1000)
            else:
                target.chmod(0o644)
        common = [
            "--tenant",
            r.tenant,
            "--node",
            device,
            "--epoch",
            r.epoch,
            "--state",
            "/state/journal",
            "--peer-policy",
            "/state/peer-policy.json",
            "--tls-cert",
            "/config/node-cert.pem",
            "--tls-key",
            "/config/node-key.pem",
        ]
        cmd=["--serve",*common,
            "--client-ca","/config/client-ca.pem",
            "--public-key","/config/launch-signer.pub",
            "--profile","lan-test-v1","--image",self.job_image,"--executable","/probe",
            "--socket","/var/run/docker.sock","--listen","0.0.0.0:8443"]
        target = r.tmp / (slot+"-creation.json")
        r.put(target,canonical(dict(slot=slot,address=self.hosts[slot],port=port,image=self.node_image,command=cmd)))
        if slot=="node5":
            plan=json.loads(target.read_bytes())
            del plan["slot"]
            r.put(path.parent/"etc"/TRUST.name/"create-founding.json",canonical(plan))
            cid=command(*pc5_manager.manager(self.manager_cfg),"/opt/saintvision/create-founding").decode()
        else:
            cid=tool("node_host_container","--founding-first","--plan",target).decode()
        assert len(cid)==64
        self.live[slot]=(cid,common)
        self.r.mark(slot+" created")

    def sign_layouts(self,doc):
        import node_layout_fleet as fleet
        from contextlib import redirect_stdout
        import io
        from unittest.mock import patch
        from node_transition_approval import secure
        r=self.r
        folder=r.tmp/"pc5"
        key=folder/"writer-operator"
        secret=secrets.token_hex(32)
        from cryptography.hazmat.primitives import serialization as ser
        r.put(key/"operator.pk8",r.operator.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,
              ser.BestAvailableEncryption(secret.encode())))
        for name in ("operator.pub","operator.spki-sha256"):
            r.put(key/name,(TRUST/name).read_bytes())
        endpoint=str(Path("tools/node_layout_endpoint.py").resolve())
        gate=[sys.executable,str(Path("tools/node_layout_gate.py").resolve())]
        r.put(TRUST/"layout-state",str(self.state).encode())
        def protected(path,owner_only=False):
            assert path.is_relative_to(folder)
            return secure(path)
        expires=datetime.fromisoformat(doc["expires"]).strftime("%Y-%m-%dT%H:%M:%SZ")
        import pc5_manager
        commands={slot:[sys.executable,endpoint] for slot in self.ids}
        commands["node5"]=[*pc5_manager.manager(self.manager_cfg),fleet.ENTRY]
        original=fleet.call
        def route(cmd,frame):
            with patch.object(fleet,"ENTRY",cmd[-1]):
                return original(cmd,frame)
        with patch.object(fleet,"call",route),patch.object(fleet,"TRUST",folder),patch.object(fleet,"secure",protected),patch.object(fleet,"password",lambda:secret.encode()),patch("builtins.input",return_value="START FIVE"),redirect_stdout(io.StringIO()):
            fleet.run(doc,self.ids,commands,self.node_image,expires,gate=gate,founding=digest(canonical(doc)))
        for slot,root in self.workers.items():
            assert (root/"founding-start.done").read_bytes()==(root/"founding-start.json").read_bytes()
            assert docker("inspect","--format","{{.State.Status}}",self.live[slot][0])=="running"
        self.r.mark("five signed layouts and first starts under live gate")

    def floor(self,slot,nonce):
        cid,common=self.live[slot]
        for _ in range(30):
            try:
                raw = docker(
                    "exec",
                    cid,
                    "/inv-node",
                    "--observe-peer-policy-floor",
                    *common,
                    "--fixed-layout-generation","1",
                    "--peer-floor-nonce",
                    nonce,
                )
                self.r.mark(slot + " observed")
                return canonical(json.loads(raw))
            except RuntimeError:
                time.sleep(0.25)
        import re
        result = subprocess.run(["docker","logs",cid],capture_output=True)
        print("node diagnosis",docker("inspect","--format","{{.State.Status}}",cid),re.findall(rb"NODE-[0-9]{4}", result.stdout+result.stderr))
        raise RuntimeError("node floor unavailable " + slot)

    def seed(self, doc):
        """Pre-existing installation history for the isolated synthetic tenant."""
        import founding_prepare as prep
        assert Path(prep.gate.__file__).parent.name == "fleet5-node-ca-founding"
        from types import SimpleNamespace
        from tests.test_founding_prepare import results
        import node_bootstrap_exchange as ex
        import node_bootstrap_issuance as boot
        from lan_pki import issue
        from rehearse import authority

        r = self.r
        scope = dict(tenant=r.tenant, epoch=r.epoch)
        now = datetime.now(timezone.utc)
        with psycopg.connect(self.dsn.read_text() if hasattr(r,'handover') else r.owner) as c:
            system, db = c.execute(
                "SELECT system_identifier::text,current_database() FROM pg_control_system()"
            ).fetchone()
        before = TRUST / "founding" / doc["operation"]
        originals = r.tmp / "originals"
        originals.mkdir(mode=0o700)
        args = results(originals, SimpleNamespace(now=now, plan=scope))
        for path in originals.iterdir():
            path.chmod(0o600)
        self.evidence = args.out
        prep.evidence(args)
        for name in ("search.md", "search.json", "provenance.json", "backup.json", "restore.json"):
            checksum = r.put(before / name, (self.evidence / name).read_bytes())
            if name.endswith(".json"):
                doc[("restoreReceipt" if name == "restore.json" else name[:-5]) + "Digest"] = checksum
        scope.update(systemIdentifier=system, database=db)
        for name, key in (
            ("root", self.root[0]),
            ("issuer", self.issuer[0]),
            ("bootstrap", r.bootstrap),
            ("transfer", r.transfer),
        ):
            r.put(
                self.public / (name + ".pub"),
                key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
            )
            r.put(self.public / (name + ".spki-sha256"), boot.pin(key.public_key()).encode())
        r.put(self.public / "signer.pub", (self.state / "signer.pub").read_bytes())
        for slot, csr in self.csrs.items():
            if slot == "control":
                role = "CP"
                observation = dict(
                    id="control-plane", ip=doc["serverIP"], executable=doc["controlExecutable"]
                )
            else:
                role = slot
                entry = doc["members"][slot]
                entry["csr"] = digest(csr)
                entry["executable"] = r.put(TRUST / "executables" / slot, self.executable)
                argv = canonical(["--client-ca", "/config/client-ca.pem", "--tls-cert",
                                  "/config/node-cert.pem", "--tls-key", "/config/node-key.pem",
                                  "--peer-policy", "/state/peer-policy.json"])
                r.put(self.public / (slot + ".argv.json"), argv)
                entry["layout"] = prep.observed_layout(argv)
                observation = dict(
                    layout=entry["layout"], commandDigest=digest(argv),
                    id=self.ids[slot],
                    ip=self.hosts[slot],
                    port=self.servers[slot].server_port,
                    executable=entry["executable"],
                )
            r.put(self.public / (role + ".csr"), csr)
            r.put(self.public / (role + ".json"), canonical(observation))
        old = authority("old", 200)
        r.put(self.public / "old-chain.pem", pem(old[1]))
        r.put(self.public / "old-devices.pem", pem(old[1]))
        r.put(
            self.public / "old-signer.pub", Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        )
        r.put(self.public / "chain.pem", pem(self.issuer[1]) + pem(self.root[1]))
        for target, source in (("ca.pem","old-chain.pem"),("devices.pem","old-devices.pem"),("signer.pub","old-signer.pub")):
            r.put(originals / target, (self.public / source).read_bytes())
        if hasattr(r, "handover"):
            grant = r.handover.prepare("installation")
        else:
            r.put(self.evidence / "confirmed.json", canonical({slot: prep.bundle(self.public,slot) for slot in prep.SLOTS}))
            grant, _ = prep.installation(self.public, scope, self.evidence, now)
        home = TRUST / "issuance/bootstrap" / r.tenant
        raw = canonical(grant)
        r.put(home / "installation.json", raw)
        r.put(home / "installation.sig", b64encode(r.bootstrap.sign(boot.DOMAIN + raw)))
        r.put(home / "installation.sha256", digest(raw).encode())
        r.put(home / "bootstrap.spki-sha256", boot.pin(r.bootstrap.public_key()).encode())
        bootstrap_leaf = issue(
            *self.issuer,
            self.keys["control"].public_key(),
            f"spiffe://saintvision.ai/tenant/{r.tenant}/control-plane/epoch/{r.epoch}",
            address=None,
            now=now,
            valid_for=timedelta(hours=40),
        )
        history = []
        for slot, cert in (
            ("root", self.root[1]),
            ("issuer", self.issuer[1]),
            ("CP", bootstrap_leaf),
            (ex.CLOSE, None),
        ):
            operation = str(uuid4()) if slot == "CP" else grant["planId"]
            if slot == "CP" and hasattr(r, "handover"):
                r.put(self.public / "history.json", canonical(dict(history=history)))
                operation = r.handover.prepare("plan")["operation"]
            req = ex.request(
                grant,
                history,
                slot,
                operation,
                secrets.token_hex(32),
                grant["expires"],
            )
            ack = b64encode(r.bootstrap.sign(ex.ACK + canonical(req))).decode()
            if cert:
                history.append(
                    dict(
                        request=req, ack=ack, result=b64encode(cert.public_bytes(Encoding.DER)).decode()
                    )
                )
            else:
                body = dict(history=history, request=req, ack=ack)
                sig = b64encode(self.issuer[0].sign(ex.SEAL + canonical(body))).decode()
                r.put(home / "closure.json", canonical(dict(body=body, signature=sig)))
        ex.verify_closure(TRUST, r.tenant)
        self.previous = before / "approval.json"

    def documents(self, doc, cli, leaves):
        from cryptography import x509
        from importlib import import_module

        issue = import_module("contracts.proposed.fleet5-node-ca-founding.prepare_leaf")
        r = self.r
        common = [
            "--public",
            self.public,
            "--dsn-file",
            self.dsn,
            "--evidence",
            self.evidence,
        ]
        if self.initial:
            r.mark("S9 plan generation start")
        else:
            common.extend(["--previous",self.previous])
        out = r.tmp / "plan"
        tool("founding_prepare", "plan", *common, "--requester", r.person, "--out", out)
        plan = json.loads((out / "plan.json").read_bytes())
        if self.initial:
            self.deadline = datetime.fromisoformat(plan["expires"])
            # Only the unsigned fixture changes. All six signed leaves are checked by production.
            from datetime import timedelta
            short = (self.deadline + timedelta(hours=43)).isoformat()
            plan["renewal"].update(controlExpiry=short,nodeExpiries=dict.fromkeys(self.ids,short))
            r.put(out/"plan.json",canonical(plan))
            r.mark("S9 plan generated")
        home = TRUST / "founding" / plan["operation"]
        for name in ("plan.json", "legacy.json", "use01b.json"):
            data = (out / name).read_bytes()
            r.put(self.public / name, data)
            r.put(home / name, data)
        doc.update(operation=plan["operation"], planDigest=digest(canonical(plan)))
        proof = r.review(cli, self.public / "plan.json", doc, "leaf-issuance")
        r.put(home / "plan-signatures.json", proof)
        r.put(self.public / "plan-signatures.json", proof)
        if not self.initial:
            assert cli("status")["predecessor"] == doc["predecessor"]
        (TRUST / "issuance/spent").mkdir(exist_ok=True)
        for slot, csr in self.csrs.items():
            role = "CP" if slot == "control" else slot
            cert = issue.issue_checked(
                self.issuer[0],
                role,
                csr,
                (self.public / "chain.pem").read_bytes(),
                canonical(plan),
                proof,
                TRUST,
                datetime.now(timezone.utc),
            )
            r.put(self.public / (plan["operation"] + "-" + role + ".pem"), cert)
            leaves[slot] = x509.load_pem_x509_certificate(cert)
            r.mark("issued " + slot)
        if self.initial:
            # Receipt uses subsecond precision; this version of assemble reads whole seconds.
            time.sleep(1.05)
            r.mark("same-second receipt guard")
        final = r.tmp / "final"
        tool("founding_prepare", "assemble", *common, "--out", final)
        path = final / "founding.json"
        value = json.loads(path.read_bytes())
        assert value["predecessor"] == doc["predecessor"] and value["kill"] == doc["kill"]
        doc.clear()
        doc.update(value)
        r.mark("assembled")
        if self.initial:
            assert r.review(cli,path,doc,"founding-begin") == b"{}"
            docker("stop","saintvision-control-plane")
            r.mark("S11 normal server stopped")
        else:
            assert r.review(cli, path, doc, "founding-succeed") == b"{}"
            assert cli("status")["predecessor"] == doc["predecessor"] and r.runs == 3
        return path

    def backup(self, *, before_plan=False):
        r = self.r
        params = psycopg.conninfo.conninfo_to_dict(r.owner)
        assert params["host"] == "127.0.0.1" and (params["dbname"].startswith("inv_test_") or (hasattr(r, "handover") and params["dbname"] == "saintvision"))
        operator = psycopg.conninfo.conninfo_to_dict(self.dsn.read_text())["user"]
        service = r.tmp / "service.conf"
        r.put(service, ("[trial]\n" + "".join(k+"="+params[k]+"\n" for k in ("dbname","host","port","user","password"))).encode())
        env = {k:v for k,v in os.environ.items() if not k.startswith(("PG","INV_"))}
        env.update(PGSERVICEFILE=str(service),PGSERVICE="trial")
        directory = r.tmp/("before-plan" if before_plan else "before-begin")
        args = ["--directory",directory,"--ledger-owner",operator]
        r.mark("NB-51a backup start")
        summary = json.loads(command(sys.executable,"tools/pc3_restore.py","backup", *args,
                         "--revision","0091_single_operator_approval","--expect-renewal","extended",env=env))
        r.mark("NB-51a backup complete")
        pin = summary["transferSha256"]
        assert pin == digest((directory/"manifest.json").read_bytes())
        if hasattr(r, "handover"):
            r.handover.restore_check(directory, pin)
            if not before_plan:
                from founding_restore_trial import before_begin
                before_begin(r.handover, directory, pin)
        if before_plan:
            assert self.count == 0
            return
        assert summary["archiveBytes"] > 0
        assert self.count==0
        r.mark("single stop proof start")
        self.capture()
        fresh=(r.window/"stopped.json").read_bytes()
        assert self.count==1
        self.stop_end=datetime.fromisoformat(json.loads(fresh)["expires"])
        r.mark("single stop proof installed")

    def budget(self,doc):
        assert self.deadline==datetime.fromisoformat(doc["expires"])
        with psycopg.connect(self.dsn.read_text()) as c:
            now,=c.execute("SELECT clock_timestamp()").fetchone()
        assert now<min(self.deadline,self.stop_end)
        print("CLOCK_BUDGET",json.dumps(dict(planElapsed=(now-self.deadline).total_seconds()+14400,
                                             planRemaining=(self.deadline-now).total_seconds(),
                                             stopRemaining=(self.stop_end-now).total_seconds())),flush=True)

    def small_job(self):
        from inv.db import Database
        from inv.observer_worker import ObservationWorker
        from lan_execution import NodeTLSClient, NodeChannels, NodePrincipal, permit, seal_permit, verify_result
        from lan_pilot import tls
        r=self.r
        assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and self.initial
        db=Database(r.runtime,recovery_epoch=r.epoch)
        client=NodeTLSClient(**{**tls(self.state),"timeout":35})
        def gate(enabled):
            with psycopg.connect(r.owner) as c:
                assert c.info.host=="127.0.0.1" and c.info.dbname.startswith("inv_test_")
                assert c.execute("SELECT count(*) FROM inv.tool_claims").fetchone()==(0,)
                assert c.execute("UPDATE inv.tenant_controls SET kill_switch=%s,version=version+1 WHERE tenant_id=%s AND kill_switch=%s",(enabled,r.tenant,not enabled)).rowcount==1
        gate(False)
        try:
            assert ObservationWorker(db,client).once(r.tenant)["observed"]==5
            node=self.ids["node2"]
            ch=NodeChannels(db).snapshot(NodePrincipal(r.tenant,node))
            state=dict(tenantId=r.tenant,nodeId=node,epoch=r.epoch)
            claim,allocations=permit(state,self.job_image,"output")
            envelope=seal_permit(claim,allocations,self.keys["signer"])
            result=verify_result(state,envelope,client.exchange(ch,envelope))
            assert result["receipt"]["exitCode"]==0
            assert result["stdout"]=="actual-node-output\n" and result["stderr"]=="actual-node-stderr\n"
            assert client.exchange(ch,envelope,observation_only=True)["receipt"]==result["receipt"]
            print("CONTAINER_JOB_OK process-started stopped cleaned output-matched receipt-reread",flush=True)
        finally:
            gate(True)
        r.mark("node2 output and gate restored")
