"""Loopback restricted API and actual signed stop proofs for interrupted founding."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from pg_fleet_founding import keys, signed, h
from pg_founding_enroll import database as base_db
from pg_founding_crash import exercise
from node_founding_approval import canonical, digest
from node_writer_window import PURPOSE
from inv.single_receipt import fingerprint
from jwt_support import jwt_fixture
from lan_pki import private_pem
import single_operator_db as auth
import node_issuance_authority as issuance


@pytest.fixture
def installed():
    from founding_linux import hosted
    hosted()
    assert os.environ.get("INV_FOUNDING_CONTAINERS") == "1"
    assert os.environ.get("INV_FOUNDING_REAL_WAIT") in ("0", "1")
    info = psycopg.conninfo.conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])
    assert info.get("host") == "127.0.0.1" and info.get("dbname") == "postgres"
    yield from base_db.__wrapped__()


@pytest.mark.parametrize("initial", [os.environ.get("INV_INITIAL_WINDOW")],
                         ids=[("four-pending" if os.environ.get("INV_PENDING")=="1" else "four-relay")
                              if os.environ.get("INV_FOUR_RELAY")=="1" else "initial-two-renewals"
                              if os.environ.get("INV_INITIAL_WINDOW")=="1" else "expired-switched-succession"])
def test_hosted_founding(installed, tmp_path, monkeypatch, request, initial):
    assert initial in ("0","1")
    exercise(installed, tmp_path, monkeypatch, request, True, "single-operator")


class Recovery:
    def __init__(self, db, tmp, tenant, epoch, trust, put, monkeypatch, kill, *, legacy=False):
        self.monkeypatch = monkeypatch
        self.tmp, self.trust, self.put, self.tenant, self.epoch = tmp, trust, put, tenant, epoch
        self.kill = kill
        self.jwt = jwt_fixture(tmp, tenant)
        self.product, self.transfer, self.operator = [Ed25519PrivateKey.generate() for _ in range(3)]
        self.people = keys(trust, monkeypatch)
        monkeypatch.setattr(issuance, "public_key", issuance.linux_public_key)
        self.bootstrap = Ed25519PrivateKey.generate()
        self.person = next(iter(self.people))
        for name, key in (
            ("operator", self.operator),
            ("issuance/product", self.product),
            ("issuance/transfer", self.transfer),
            ("issuance/bootstrap", self.bootstrap),
        ):
            put(
                trust / (name + ".pub"),
                key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
            )
            put(trust / (name + ".spki-sha256"), fingerprint(key).encode())
        put(tmp / "product.pem", private_pem(self.product))
        self.owner = psycopg.conninfo.make_conninfo(
            os.environ["INV_TEST_ADMIN_DSN"], dbname=db.info.dbname
        )
        if legacy:
            self.runtime = (tmp / "state/admin.dsn").read_text().strip()
            self.login = psycopg.conninfo.conninfo_to_dict(self.runtime)["user"]
            assert self.login == "inv_lan_runtime"
        else:
            self.login = "restricted_" + uuid4().hex[:12]
            password = uuid4().hex
            db.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE inv_kernel").format(
                    sql.Identifier(self.login), sql.Literal(password)
                )
            )
            self.runtime = psycopg.conninfo.make_conninfo(self.owner, user=self.login, password=password)
        import node_writer_evidence
        self.logins = None if legacy else node_writer_evidence.logins(db)
        self.container = uuid4().hex * 2
        self.window = trust / "writer-windows" / tenant / epoch
        self.single = False
        self.runs = 0
        self.timed = os.environ.get("INV_FOUNDING_REAL_WAIT") == "1"
        if self.timed:
            assert os.environ.get("INV_FOUNDING_CONTAINERS") == "1"
        self.started = None
        self.events = []

    def mark(self, label):
        if not self.timed:
            print("FOUNDING_DRY", label, flush=True)
            return
        now = time.monotonic()
        if self.started is None:
            self.started = self.last = now
        stage = dict(
            stage=label,
            elapsedSeconds=round(now - self.started, 3),
            durationSeconds=round(now - self.last, 3),
            utc=datetime.now(timezone.utc).isoformat(),
        )
        self.last = now
        self.events.append(stage)
        print("FOUNDING_TIME", json.dumps(stage), flush=True)

    def setup(self, db, mode):
        tenant, actor, person = self.tenant, self.jwt.subject("requester"), self.person
        self.single = mode == "single-operator"
        auth.tenant_scope(db, tenant)
        if self.single:
            db.execute(
                """INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
            VALUES(%s,%s,%s,true,true,true,true)""",
                (tenant, actor, person),
            )
            db.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,'test')", (tenant, h(8), h(9)))
            measurement, result = auth.measure_login(db, tenant, actor)
            db.execute(
                """SELECT inv.change_approval_mode(%s,'single-operator',0,%s,%s,%s,%s,%s,%s,%s,
                'synthetic','fixture','test')""",
                (
                    tenant,
                    person,
                    actor,
                    auth.CLIENT,
                    measurement,
                    result,
                    fingerprint(self.product),
                    b"{}",
                ),
            )
        else:
            req, kill = str(uuid4()), self.kill
            db.execute(
                """INSERT INTO inv.containment_requests
                (tenant_id,operation,key,request_id,subject_id,reason_code,request_hash,response)
                VALUES(%s,'kill','test',%s,'req','maintenance',%s,jsonb_build_object('approvalId',%s::text))""",
                (tenant, req, h(0), kill),
            )
            db.execute(
                """INSERT INTO inv.containment_approvals
                (tenant_id,approval_id,key,requester_id,requester_person_id,operation,expected_version,gate_version,
                 recovery_epoch,reason_code,content_digest,request_hash,status,expires_at,consumed_request_id)
                VALUES(%s,%s,'test','req',%s,'kill',0,0,%s,'maintenance',%s,%s,'consumed',now()+interval '5 minutes',%s)""",
                (tenant, kill, person, self.epoch, h(0), h(0), req),
            )
            for i, voter in enumerate(list(self.people)[1:]):
                db.execute(
                    """INSERT INTO inv.containment_votes
                    (tenant_id,approval_id,actor_id,person_id,key,decision,request_hash)
                    VALUES(%s,%s,%s,%s,%s,'approve',%s)""",
                    (tenant, kill, str(i), voter, str(i), h(i)),
                )
        return actor, person

    def stopped(self, started):
        finished = datetime.now(timezone.utc)
        self.runs += 1
        record = [
            self.container,
            "exited",
            0,
            False,
            False,
            started.isoformat(),
            finished.isoformat(),
            0,
            "no",
        ]
        self.put(self.tmp / "inspection.json", canonical(record))
        raw = canonical(
            dict(
                purpose=PURPOSE,
                expires=(finished + timedelta(hours=2)).isoformat(),
                tenant=self.tenant,
                epoch=self.epoch,
                writers={"fixture": record},
                logins=self.logins,
            )
        )
        self.put(self.window / "stopped.json", raw)
        self.put(self.window / "stopped.sig", self.operator.sign(PURPOSE.encode() + b"\0" + raw))
        return raw

    @contextmanager
    def server(self, options):
        config = dict(
            identity=dict(
                tenant_id=self.tenant,
                issuer=self.jwt.issuer,
                audience=self.jwt.audience,
                client_ids=["synthetic-web"],
                jwks_file=str(self.jwt.path),
            ),
            allowedOrigins=["https://web.invalid"],
            approvalOnly=options,
        )
        if self.single:
            config["approvalLogin"] = dict(portalOrigin="https://web.invalid")
            if options["purpose"] == "leaf-issuance":
                config["approvalLogin"]["receiptKeyFile"] = str(self.tmp / "product.pem")
        path = self.tmp / "restricted.json"
        self.put(path, canonical(config))
        env = dict(
            os.environ,
            INV_API_CONFIG=str(path),
            INV_RUNTIME_DSN=self.runtime,
            INV_RECOVERY_EPOCH=self.epoch,
        )
        env.pop("INV_TEST_ADMIN_DSN", None)
        sock = socket.socket()  # bound but not listening, so nothing else is given this port before its server starts
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        if os.name == "nt":
            sock.close()
        started = datetime.now(timezone.utc)
        old = (self.window / "stopped.json").read_bytes()
        exe = sys.executable
        if os.name == "nt":
            import site

            exe = sys._base_executable
            env["PYTHONPATH"] += os.pathsep + os.pathsep.join(site.getsitepackages())
        with subprocess.Popen(
            [
                exe,
                "-m",
                "uvicorn",
                "inv.app:create_configured_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
                "--no-proxy-headers",
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        ) as process:
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10
                ) as api:
                    for _ in range(300):
                        if process.poll() is not None:
                            import re

                            names = re.findall(
                                rb'File ".*?([a-zA-Z0-9_]+.py)", line (\d+)', process.stderr.read()
                            )
                            raise AssertionError(("restricted startup failed", names[-8:]))
                        try:
                            health = api.get("/healthz")
                            break
                        except httpx.ConnectError:
                            time.sleep(0.1)
                    else:
                        pytest.fail("no restricted listener")
                    assert health.json() == {"status": "ok", "approvalOnly": True}
                    assert api.post("/v1/operations/kill-switch/clear", json={}).status_code == 404
                    assert api.post("/v1/projects/p/runs", json={}).status_code == 404
                    yield api
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=15)
        assert old != self.stopped(started)

    def review(self, cli, path, doc, purpose):
        issuing = purpose == "leaf-issuance"
        raw = path.read_bytes()
        options = {
            k: doc[k]
            for k in (
                "epoch",
                "kill",
                "approvalMode",
                "approvalModeVersion",
                "operation",
                "predecessor",
                "planDigest",
            )
        }
        options.update(newLeaf=True, purpose=purpose, documentDigest=digest(raw))
        self.mark(purpose + " submit")
        if self.single:
            registered = cli("register", path)
            self.mark(purpose + " registered")
            if not getattr(getattr(self,"linux",None),"initial",False):
                import node_approval_server as companion
                from node_founding_approval import parse
                previous = self.trust/"founding"/doc["predecessor"]["operation"]/"approval.json"
                with self.monkeypatch.context() as patch:
                    if os.name == "nt":
                        import node_founding_status, node_bootstrap_windows
                        for module in (companion,node_founding_status,node_bootstrap_windows):
                            patch.setattr(module,"secure",lambda p: p.resolve(strict=True).relative_to(self.tmp) and p)
                    dsn = (self.tmp/"state/admin.dsn").read_text()
                    clock = companion.db_time
                    if os.name=="nt": patch.setattr(companion, "db_time", lambda c: clock(c)+timedelta(minutes=60))
                    with psycopg.connect(dsn) as c:
                        result = companion.verified_target(c,previous.read_bytes(),raw,self.trust)
                        assert c.execute("SHOW transaction_read_only").fetchone()==("on",)
                        assert c.execute("SHOW transaction_isolation").fetchone()==("repeatable read",)
                        assert result==options
                    altered = parse(raw)
                    if issuing:
                        altered["members"]["node3"]["endpoint"]="https://192.0.2.10:1234"
                    else:
                        altered["predecessor"]["checkpoint"]="0"*64
                    with pytest.raises(ValueError), psycopg.connect(dsn) as c:
                        companion.verified_target(c,previous.read_bytes(),canonical(altered),self.trust)
                    if hasattr(self,"linux"):
                        self.linux.input_document=path
                        self.linux.input_approval=previous
                    options = result
                    print("READ_ONLY_TARGET",purpose,flush=True)
        with self.linux.api(options) if hasattr(self, "linux") else self.server(options) as api:
            route = "/v1/operations/single-documents/"
            headers = {"Authorization": "Bearer " + self.jwt.token(), "Idempotency-Key": "test-key"}
            if not self.single:
                assert api.get(route + str(uuid4()), headers=headers).status_code == 404
                return_signature = signed(json.loads(raw), self.people)[1]
            else:
                route += registered["documentId"]
                view = api.get(route, headers=headers)
                assert view.status_code == 200 and view.json()["document"].encode() == raw
                assert api.post(route + "/challenge", headers=headers, json={}).status_code == 409
                if self.timed:
                    self.mark(purpose + " challenged early and refused")
                    target = datetime.fromisoformat(registered["notBefore"])
                    delay = (target - datetime.now(timezone.utc)).total_seconds()
                    assert 0 < delay <= 601
                    self.mark(purpose + " wait start")
                    time.sleep(delay + 0.2)
                    headers["Authorization"] = "Bearer " + self.jwt.token()
                    self.mark(purpose + " wait complete")
                else:
                    with psycopg.connect(self.owner) as c:
                        auth.tenant_scope(c, self.tenant)
                        print("SHORTENED_10_MINUTE_APPROVAL_WAIT", purpose, flush=True)
                        auth.pass_wait(c, self.tenant, registered["requestId"])
                nonce = api.post(route + "/challenge", headers=headers, json={}).json()["nonce"]
                time.sleep(1.1)
                signed_headers = {
                    "Authorization": "Bearer "
                    + self.jwt.token(
                        claims=dict(
                            client_id="sv-approval",
                            azp="sv-approval",
                            auth_time=int(time.time()),
                            nonce=nonce,
                            amr=["pwd", "otp"],
                        )
                    ),
                    "Idempotency-Key": "operator-vote",
                }
                decision = api.post(
                    route + "/decision",
                    headers=signed_headers,
                    json=dict(decision="approve", contentDigest=digest(raw), nonce=nonce),
                )
                assert (
                    decision.status_code == 200
                    and decision.json()["operatorDecision"]["decision"] == "approve"
                )
                self.mark(purpose + " approved")
                return_signature = b"{}"
                if issuing:
                    assert api.get(route + "/use-receipt", headers=headers).status_code == 403
                    cli("export-issuance", path)
                    self.mark("issuance consumed")
                    result = api.get(route + "/use-receipt", headers=headers)
                    assert result.status_code == 200
                    return_signature = issuance.transfer(
                        json.loads(raw), raw, result.json(), self.transfer, self.trust
                    )
                    self.mark("receipt verified and countersigned")
        if not getattr(getattr(self, "linux", None), "initial", False):
            self.mark(purpose + " stopped and signed")
        return return_signature

    def documents(self, doc, cli, legacy, keys, issuer, chain, leaves):
        from cryptography import x509
        from lan_pki import fingerprint as pin
        from importlib import import_module

        issue = import_module("contracts.proposed.fleet5-node-ca-founding.prepare_leaf")
        self.monkeypatch.setattr(
            issue.gate, "secure", lambda p: p.resolve(strict=True).relative_to(self.tmp) and p
        )
        if os.name == "nt":
            import node_bootstrap_windows

            self.monkeypatch.setattr(
                node_bootstrap_windows,
                "secure",
                lambda p: p.resolve(strict=True).relative_to(self.tmp) and p,
            )
        (self.trust / "issuance/spent").mkdir(exist_ok=True)
        csrs = {}
        for slot in ["control", *doc["members"]]:
            cn = "control-plane" if slot == "control" else doc["members"][slot]["id"]
            name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn)])
            csrs[slot] = (
                x509.CertificateSigningRequestBuilder()
                .subject_name(name)
                .sign(keys[slot], None)
                .public_bytes(Encoding.PEM)
            )
            if slot != "control":
                doc["members"][slot]["csr"] = digest(csrs[slot])
        home = self.trust / "founding" / doc["operation"]
        scope = {k: doc[k] for k in ("tenant", "epoch", "operation")}
        past = dict(scope, oldChain=h(202), forbiddenSpki=[h(203)], oldNodeIds=[legacy])
        self.put(home / "legacy.json", canonical(past))
        usage = canonical(
            dict(
                scope,
                caDigest=doc["caDigest"],
                controlSpki=doc["controlSpki"],
                status="unused",
                leaves=[],
            )
        )
        self.put(home / "use01b.json", usage)
        plan = {
            k: doc[k]
            for k in (
                "tenant",
                "epoch",
                "operation",
                "requester",
                "approvalMode",
                "approvalModeVersion",
                "expires",
                "caDigest",
                "signerSpki",
                "renewal",
            )
        }
        plan.update(
            purpose="saintvision/node-fleet-founding/issuance/v1",
            control=dict(spki=doc["controlSpki"], csr=digest(csrs["control"])),
            members={
                s: {k: r[k] for k in ("id", "endpoint", "csr", "spki")}
                for s, r in doc["members"].items()
            },
            use01b=dict(recordDigest=digest(usage), status="unused", leaves=[]),
            oldChain=past["oldChain"],
            forbiddenSpki=past["forbiddenSpki"],
        )
        doc["planDigest"] = self.put(home / "plan.json", canonical(plan))
        self.put(
            home / "plan-signatures.json", self.review(cli, home / "plan.json", doc, "leaf-issuance")
        )
        assert cli("status")["predecessor"] == doc["predecessor"]
        for slot, csr in csrs.items():
            cert = issue.issue_checked(
                issuer[0],
                "CP" if slot == "control" else slot,
                csr,
                chain,
                canonical(plan),
                (home / "plan-signatures.json").read_bytes(),
                self.trust,
                datetime.now(timezone.utc),
            )
            self.mark("issued " + slot)
            leaves[slot] = x509.load_pem_x509_certificate(cert)
            if slot == "control":
                self.put(home / "material/control-cert.pem", cert)
                doc["controlCertificate"] = pin(leaves[slot])
            else:
                self.put(home / "material" / slot / "node-cert.pem", cert)
                policy = home / "material" / slot / "peer-policy.json"
                data = json.loads(policy.read_bytes())
                data["clientFingerprints"] = [doc["controlCertificate"]]
                doc["members"][slot].update(
                    leaf=pin(leaves[slot]), policy=self.put(policy, canonical(data))
                )
        self.put(home / "approval.json", canonical(doc))
        self.put(home / "proof.json", self.review(cli, home / "approval.json", doc, "founding-succeed"))
        assert cli("status")["predecessor"] == doc["predecessor"] and self.runs == 3
        return home / "approval.json"
