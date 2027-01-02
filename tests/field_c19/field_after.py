"""After the founding is complete: five bindings, a new server configuration, one table, and the read-only comparison.

Two things here are not the product's own state: a hand-written "first renewal finished" journal, and the channel
version rule of the disposable copy of founding_execution.py (2 -> 1). The first renewal itself is tested elsewhere.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common import REPO, SHA, Site, note, run
from founding_linux import docker, TRUST, canonical, digest, private_pem

API, WORK, BASE = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/"
PLACE = Path("/etc/saintvision/founding-server")
STATE, IMAGES, PIN = "창설에 쓴 상태 폴더의 절대 경로", "정식 이미지 기록 폴더의 절대 경로", "따로 적어 둔 images.json의 SHA-256 64자"
PROJECT = "prj_" + "0" * 24 + "01"


def after(self):
    r, work = self.r, self.field["work"]
    with psycopg.connect(r.owner) as c:
        c.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (r.tenant, PROJECT))
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'synthetic','synthetic')", (r.tenant,))  # an organisation that already has accounts
    docker("exec", "saintvision-postgres", "createdb", "-U", "postgres", "saintvision")
    name = conninfo_to_dict(r.owner)["dbname"]
    docker("exec", "saintvision-postgres", "bash", "-c", f"set -o pipefail; pg_dump -U postgres {name} | psql -q -U postgres -d saintvision -v ON_ERROR_STOP=1 >/dev/null")
    self.site = make_conninfo(r.owner, dbname="saintvision")
    self.ledger = make_conninfo(self.dsn.read_text().strip(), dbname="saintvision")
    self.hidden = [conninfo_to_dict(x)["password"] for x in (r.owner, r.runtime, self.ledger)]
    profile = images(self)
    path = bindings(self, profile)
    home = configure(self, path)
    serve(self)
    assign(self, home)
    renewed(self, home, path)
    docker("exec", "saintvision-postgres", "dropdb", "-U", "postgres", "--force", "saintvision")  # the fixture removes its roles next


def images(self):
    """The records the build job would leave, for the images of this run."""
    work = self.field["work"] / "images"
    work.mkdir(mode=0o700)
    index = dict(sha=SHA)
    for name, image, program in (("node", self.node_image, self.executable), ("workload", self.job_image, b"probe")):
        label = f"reviewed-{name}-linux-amd64"
        row = dict(revision=SHA, platform="linux/amd64", tag=f"localhost/sv-{name}-candidate:{SHA}", imageId=image, manifest="sha256:" + "3" * 64,
                   executable=digest(program), archive="sha256:" + "4" * 64, **({} if name == "node" else dict(python="5" * 64)))
        raw = canonical(row)
        self.r.put(work / label / "evidence.json", raw)
        index[label] = dict(row, evidenceSHA256=digest(raw))
    self.r.put(work / "images.json", canonical(index))
    self.images = {STATE: self.state, IMAGES: work, PIN: digest((work / "images.json").read_bytes())}
    from node_workspace_profile_digest import fingerprint
    profile = dict(json.loads((REPO / "deploy/release/training-profile.example.json").read_bytes()), images=[self.job_image])
    self.scope = TRUST / "workspace-profiles" / self.r.tenant / self.r.epoch
    self.r.put(self.scope / "baseline.sha256", fingerprint(dict(default=profile, destinations=[profile] * 4)).encode())
    for folder in (self.scope, self.scope.parent, self.scope.parent.parent):
        folder.chmod(0o700)
    return profile


def bindings(self, profile):
    with Site(pc3=True, hide=self.hidden) as t:
        who = conninfo_to_dict(self.ledger)["user"]
        named = {**{k: v for k, v in self.images.items() if k != STATE}, "NB-138의 창설 표 계정 이름": who}
        # The product's own file points at the trial's database; the block wants the site's name, so the same login with that name is there for the time of the block.
        file, kept = self.dsn, self.dsn.read_bytes()
        assert file == self.state / "admin.dsn"

        def road(dsn, **more):
            part = {k: v for k, v in conninfo_to_dict(dsn).items() if k in ("user", "password")}
            file.write_text(make_conninfo("", **{**dict(host="127.0.0.1", port="5432", dbname="saintvision"), **part, **more}) + "\n")
        # The fixture's folder is open to read. The site's is root's alone (NB-256 checks it), so it has that shape while the block runs.
        t.no("no folder at the fixed place", "NB-159", named, str(PLACE), 2)
        for folder in reversed(PLACE.parents):
            folder.mkdir(mode=0o755, exist_ok=True)
        PLACE.mkdir(mode=0o700)
        run("mount", "--bind", str(self.state), str(PLACE))
        t.no("a folder others can read", "NB-159", named, "root만 여는 접속 파일이 아닙니다")
        was = self.state.stat()
        os.chown(self.state, 0, 0)
        self.state.chmod(0o700)
        t.no("another database in the file", "NB-159", named, "대상이나 계정이 다릅니다")
        road(self.site)
        t.no("the DBA instead", "NB-159", named, "대상이나 계정이 다릅니다")
        t.no("the DBA by name", "NB-159", {**named, "NB-138의 창설 표 계정 이름": "postgres"}, "적은 계정이 아니거나")
        t.no("not a name", "NB-159", {**named, "NB-138의 창설 표 계정 이름": "a b"}, "계정 이름입니다", 2)
        road(self.ledger, options="-c role=none")
        t.no("more than the five parts", "NB-159", named, "대상이나 계정이 다릅니다")
        road(self.ledger, password="0" * 64)
        t.no("a wrong password", "NB-159", named, "읽거나 접속하지 못했습니다")
        road(self.ledger)
        file.chmod(0o640)
        t.no("a file others can read", "NB-159", named, "root만 여는 접속 파일이 아닙니다")
        file.chmod(0o600)
        file.rename(self.state / "kept.dsn")
        file.symlink_to(self.state / "kept.dsn")
        t.no("a link instead of the file", "NB-159", named, "root만 여는 접속 파일이 아닙니다")
        file.unlink()
        (self.state / "kept.dsn").rename(file)
        above = PLACE.parent.stat().st_mode & 0o7777
        PLACE.parent.chmod(0o777)
        t.no("a folder above that others can change", "NB-159", named, "다른 계정이 바꿀 수 있습니다")
        PLACE.parent.chmod(above)
        name = sql.Identifier(who)
        with psycopg.connect(self.site, autocommit=True) as c:
            given, = c.execute("SELECT coalesce(string_agg(roleid::regrole::text, ' '), '') FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=%s)", (who,)).fetchone()
            kept_by = c.execute("SELECT ledger_operator::text FROM sv_transition.installation_authority").fetchall()
            note("FACT the founding account", "named by the installation", kept_by == [(who,)], "roles", given)
            c.execute("UPDATE sv_transition.installation_authority SET ledger_operator='postgres'")
            t.no("not the account of the installation", "NB-159", named, "NB-138이 창설 기록에 적은 계정이 아니거나")
            c.execute("UPDATE sv_transition.installation_authority SET ledger_operator=%s", (who,))
            for label, give, back in (("one role too many", "GRANT inv_kernel TO {}", "REVOKE inv_kernel FROM {}"),
                                      ("it can hand its role on", "GRANT pg_read_all_stats TO {} WITH ADMIN OPTION", "REVOKE ADMIN OPTION FOR pg_read_all_stats FROM {}")):
                c.execute(sql.SQL(give).format(name))
                t.no(label, "NB-159", named, "속한 역할이 다릅니다")
                c.execute(sql.SQL(back).format(name))
            c.execute(sql.SQL("ALTER ROLE {} CREATEDB").format(name))
            t.no("it can make databases", "NB-159", named, "큰 권한")
            c.execute(sql.SQL("ALTER ROLE {} NOCREATEDB").format(name))
        # Another server under the approved name: the port still answers with the first one.
        image = json.loads(docker("inspect", "saintvision-postgres"))[0]["Image"]
        docker("rename", "saintvision-postgres", "kept-postgres")
        t.no("no container of that name", "NB-159", named, "읽거나 접속하지 못했습니다")
        docker("run", "-d", "--pull", "never", "--network", "none", "--name", "saintvision-postgres", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_DB=saintvision", image)
        for _ in range(60):  # the first start of the image stops once; only the last one listens on TCP
            if subprocess.run(["docker", "exec", "saintvision-postgres", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], capture_output=True, stdin=subprocess.DEVNULL).returncode == 0:
                break
            time.sleep(1)
        t.no("the container of another database", "NB-159", named, "컨테이너의 DB가 아닙니다")
        docker("rm", "-f", "-v", "saintvision-postgres")
        docker("rename", "kept-postgres", "saintvision-postgres")
        t.no("another image record", "NB-159", {**named, PIN: "0" * 64}, "RELEASE_PIN_DIFFERS")
        out = t.ok("NB-159", named, "BINDINGS_READY")
        file.write_bytes(kept)
        run("umount", str(PLACE))
        PLACE.rmdir()
        os.chown(self.state, was.st_uid, was.st_gid)
        self.state.chmod(was.st_mode & 0o7777)
    path = Path(re.search(r"저장: (\S+)", out)[1])
    self.given = json.loads(path.read_bytes())
    assert {s: b["nodeId"] for s, b in self.given["bindings"].items()} == self.ids
    assert all(b["profile"] == profile for b in self.given["bindings"].values())
    return path


def configure(self, path):
    r, home = self.r, self.field["work"] / "config"
    home.mkdir(mode=0o700)

    def tls(root, tag=""):  # one folder feeds both volumes, so the two configurations use different file names
        return dict(ca_file=f"{root}/{tag}ca.pem", certificate_file=f"{root}/{tag}control-cert.pem", key_file=f"{root}/{tag}control-key.pem")
    old = "nod_" + "0" * 26
    config = dict(identity=dict(tenant_id=r.tenant, issuer=r.jwt.issuer, audience=r.jwt.audience, client_ids=["synthetic-web"], jwks_file=API + "/jwks.json"),
                  allowedOrigins=["https://web.invalid"], approvalLogin=dict(portalOrigin="https://web.invalid", receiptKeyFile=API + "/product.pem"),
                  workspace=dict(workingRoot=BASE + "working", nodeId=old, resources=dict(cpu="old", memory="old"), profile=dict(version="old"),
                                 policyVersion="policy-v1", signingKeyFile=API + "/signer.pem", tls=tls(API), gitRepositories=[], destinations=[],
                                 snapshotObjectRoot=BASE + "objects", restoreRoot=BASE + "restore"))
    worker = dict(tenantId=r.tenant, tls=tls(WORK, "worker-"), outputRoot=BASE + "objects",
                  renewal=dict(keyFiles=[WORK + "/renewal.pem"], policyVersions=["policy-v1"], profileVersions=["training:renewable:2"]))
    for name, data in (("api.json", canonical(config)), ("worker.json", canonical(worker)), ("jwks.json", r.jwt.path.read_bytes()),
                       ("product.pem", private_pem(r.product)), ("renewal.pem", private_pem(Ed25519PrivateKey.generate()))):
        r.put(home / name, data)
    dsn = self.field["work"] / "runtime.dsn"
    self.runtime = make_conninfo(r.runtime, dbname="saintvision")
    r.put(dsn, make_conninfo(self.runtime, host="saintvision-postgres", port=5432).encode())
    self.values = {"S13이면 first, S14 뒤면 renewed": "first", "창설 원문 파일의 절대 경로": self.founding, STATE: self.state,
                   "S4 설정 폴더를 복사한 새 폴더의 절대 경로": home, "NB-159가 만든 bindings.json의 절대 경로": path, "실행용 접속 문자열 파일의 절대 경로": dsn,
                   "승인된 backend 이미지의 sha256: ID": docker("image", "inspect", "--format", "{{.Id}}", "founding-api:trial"),
                   "새 API 설정 볼륨 이름": "field-api-1", "새 worker 설정 볼륨 이름": "field-worker-1"}
    with Site(pc3=True, hide=self.hidden) as t:
        other = self.field["work"] / "other-bindings.json"
        swapped = json.loads(path.read_bytes())
        swapped["bindings"]["node1"]["nodeId"], swapped["bindings"]["node2"]["nodeId"] = self.ids["node2"], self.ids["node1"]
        r.put(other, canonical(swapped))
        t.no("two slots exchanged", "NB-154", {**self.values, "NB-159가 만든 bindings.json의 절대 경로": other}, "이 창설의 다섯 대와")
        t.no("no renewal yet", "NB-154", {**self.values, "S13이면 first, S14 뒤면 renewed": "renewed"})
        missing = self.field["work"] / "missing"
        shutil.copytree(home, missing)
        missing.chmod(0o700)
        r.put(missing / "worker.json", canonical({k: v for k, v in worker.items() if k != "renewal"}))
        t.no("no renewal list", "NB-154", {**self.values, "S4 설정 폴더를 복사한 새 폴더의 절대 경로": missing}, "갱신 목록")
        assert not docker("volume", "ls", "-q", "--filter", "name=field-")
        t.ok("NB-154", self.values, "SERVER_CONFIG_READY", limit=240)
        t.no("existing volumes", "NB-154", self.values, "이미 있는 볼륨", 2)
    space = json.loads((home / "api.json").read_bytes())["workspace"]
    assert [space["nodeId"], *(d["nodeId"] for d in space["destinations"])] == list(self.ids.values())
    assert "gitRepositories" in space and not any(set(d) & {"gitRepositories", "destinations", "snapshotObjectRoot", "restoreRoot"} for d in space["destinations"])
    return home


def serve(self):
    for folder in ("working", "objects", "restore"):
        path = Path(BASE) / folder
        path.mkdir(parents=True, exist_ok=True)
        os.chown(path, 65532, 65532)
        path.chmod(0o700)
    docker("rm", "-f", "saintvision-control-plane")
    binds = [x for f in ("working", "objects", "restore") for x in ("--mount", f"type=bind,source={BASE}{f},target={BASE}{f}")]
    docker("run", "-d", "--name", "saintvision-control-plane", "--network", "founding", "--publish", "127.0.0.1:8080:8080",
           "--mount", f"type=volume,source=field-api-1,target={API},readonly", *binds, "-e", f"INV_API_CONFIG={API}/api.json",
           "-e", "INV_RUNTIME_DSN", "-e", "INV_RECOVERY_EPOCH", "founding-api:trial",
           env=dict(os.environ, INV_RUNTIME_DSN=make_conninfo(self.runtime, host="saintvision-postgres", port=5432), INV_RECOVERY_EPOCH=self.r.epoch))
    import httpx
    with httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False, timeout=5) as client:
        for _ in range(100):
            try:
                health = client.get("/healthz")
                break
            except httpx.TransportError:
                time.sleep(0.3)
        else:
            raise AssertionError("server with the founded configuration did not start")
        note("OK founded configuration serves", health.status_code, "readyz", client.get("/readyz").status_code)
    from inv.db import Database
    from inv.node_transport import NodeTLSClient
    from inv.observer_worker import ObservationWorker
    from lan_pilot import tls
    watcher = ObservationWorker(Database(self.runtime, recovery_epoch=self.r.epoch), NodeTLSClient(**tls(self.state)))
    for turn in range(1, 5):  # the observer service does the same every few seconds
        seen = watcher.once(self.r.tenant)
        with psycopg.connect(self.site) as c:
            c.execute("SELECT set_config('inv.tenant_id',%s,false)", (self.r.tenant,))
            linked, = c.execute("SELECT count(*) FROM inv.business_node_links WHERE tenant_id=%s", (self.r.tenant,)).fetchone()
            why = sorted({r for r, in c.execute("SELECT public.business_node_state(tenant_id,node_id,NULL,false)->>'reason' FROM inv.nodes WHERE tenant_id=%s", (self.r.tenant,))})
        note("FACT observer pass", turn, json.dumps(seen), "linked", linked, "reasons", *why)
        if linked == 5:
            break
        time.sleep(3)


def assign(self, home):
    table = {**self.images, "node1.json부터 node5.json까지 있는 폴더의 절대 경로": self.limits, "지금 서버에 넣은 api.json 원본의 절대 경로": home / "api.json",
             "프로젝트 번호 prj_": PROJECT, "프로젝트의 총 밀리코어": "2500", "프로젝트의 총 바이트": str(5 * (64 << 20)),
             "결과 저장 한도 바이트. 바꾸지 않으면 none": "none", "기록에 남길 사유": "field block check"}

    def match(gate):
        return {"조직 UUID": self.r.tenant, "프로젝트 번호 prj_": PROJECT, "배정을 열기 전이면 closed, 연 뒤 첫 작업 직전이면 open": gate}
    self.match = match
    same = str
    with Site(pc3=True, hide=self.hidden) as t:
        t.no("nothing registered", "NB-161", match("closed"), "자원 등록이 없음")
        t.no("no installer files", "NB-160", table, "먼저 NB-256을 붙입니다. STEP=open", 2)
        part, road = conninfo_to_dict(self.site), Path("/run/sv-install-db")  # NB-256 itself is tested in login.py; here only its two files
        road.mkdir(mode=0o700)
        self.r.put(road / "pass", f"127.0.0.1:5432:saintvision:postgres:{part['password']}\n".encode())
        t.no("wrong code", "NB-160", table, "아무것도 바꾸지 않았습니다", confirm=lambda code: "00000000", limit=400)
        with psycopg.connect(self.site) as c:
            assert c.execute("SELECT (SELECT count(*) FROM inv.node_execution_limits),(SELECT count(*) FROM inv.project_nodes)").fetchone() == (0, 0)
        out = t.no("before the first renewal", "NB-160", table, "멈춘 줄: 6", confirm=same, limit=400)
        assert "적용한 줄: 1 2 3 4 5" in out and "하지 않은 줄: 7 8 9 10 11 12 13 14 15 16" in out, out[-900:]
        self.r.put(self.scope / "source.path", str(home / "api.json").encode())
        self.r.put(self.state / "leaf-rotation-batch.json", canonical(dict(phase="finalized", stagedNodeIds=sorted(self.ids.values()))))
        tool = REPO / "tools/founding_execution.py"
        text = tool.read_text("utf-8")
        assert text.count("ch.version >= 2") == 1
        tool.write_text(text.replace("ch.version >= 2", "ch.version >= 1"), "utf-8")
        out = t.ok("NB-160", table, "EXECUTION_READY 16", confirm=same, limit=400)
        assert out.count("(이미 같음)") == 5
        out = t.ok("NB-160", table, "EXECUTION_READY 16", confirm=same, limit=400)
        assert out.count("(이미 같음)") == 11
        t.ok("NB-161", match("closed"), "WORKSPACE_MATCHES 5 nodes 5 assigned 5")
        t.no("gate still closed", "NB-161", match("open"), "GATE와 다름")

        def changed(label, wanted, *change):
            """One wrong row at a time; the row is restored afterwards."""
            with psycopg.connect(self.site) as c:
                c.execute("SET session_replication_role=replica")
                assert c.execute(change[0], change[1]).rowcount == 1, label
            t.no(label, "NB-161", match("closed"), wanted)
            with psycopg.connect(self.site) as c:
                c.execute("SET session_replication_role=replica")
                assert c.execute(change[2], change[1]).rowcount == 1, label
        node = self.ids["node4"]
        changed("four assigned", "프로젝트 배정이 쓰는 노드와 다름", "UPDATE inv.project_nodes SET enabled=false WHERE node_id=%s", (node,),
                "UPDATE inv.project_nodes SET enabled=true WHERE node_id=%s")
        changed("four channels", "서명된 이탈 마감도 확인하지 못했습니다", "UPDATE inv.node_channels SET enabled=false WHERE node_id=%s", (node,),
                "UPDATE inv.node_channels SET enabled=true WHERE node_id=%s")
        changed("no long-run limit", "장기 실행 한도가 없음", "UPDATE inv.node_execution_limits SET protocol_max=1 WHERE node_id=%s", (node,),
                "UPDATE inv.node_execution_limits SET protocol_max=2 WHERE node_id=%s")
        changed("open gate", "GATE와 다름", "UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s", (self.r.tenant,),
                "UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s")
        stranger = "nod_" + "0" * 24 + "77"
        with psycopg.connect(self.site) as c:
            c.execute("SET session_replication_role=replica")
            c.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,true)", (self.r.tenant, PROJECT, stranger))
        t.no("a sixth node assigned", "NB-161", match("closed"), "더 있음: ['" + stranger)
        with psycopg.connect(self.site) as c:
            c.execute("SET session_replication_role=replica")
            c.execute("DELETE FROM inv.project_nodes WHERE node_id=%s", (stranger,))
        t.ok("NB-161", match("closed"), "WORKSPACE_MATCHES 5 nodes 5 assigned 5")


def renewed(self, home, path):
    """The second use after NB-141, against a batch record written from the channels as they are."""
    r, state = self.r, self.state
    with psycopg.connect(self.site) as c:
        rows = c.execute("SELECT node_id,version,certificate_sha256 FROM inv.node_channels WHERE tenant_id=%s AND enabled", (r.tenant,)).fetchall()
    leaf = x509.load_pem_x509_certificates((state / "control-cert.pem").read_bytes())[0]
    batch = dict(tenantId=r.tenant, recoveryEpoch=r.epoch, nextControlCertificateSHA256=digest(leaf.public_bytes(ser.Encoding.DER)),
                 nodes=[dict(nodeId=n, targetChannelVersion=v, nextNodeCertificateSHA256=h) for n, v, h in rows])
    bundle = self.field["work"] / "batch"
    bundle.mkdir(mode=0o700)

    def record(value):
        r.put(bundle / "batch.json", canonical(value))
        r.put(state / "leaf-rotation-batch.json", canonical(dict(phase="switched", stagedNodeIds=[n for n, *_ in rows], bundlePath=str(bundle),
                                                                 batchDigest=digest(canonical(value)))))
    again = self.field["work"] / "config-2"
    shutil.copytree(home, again)
    again.chmod(0o700)
    values = {**self.values, "S13이면 first, S14 뒤면 renewed": "renewed", "S4 설정 폴더를 복사한 새 폴더의 절대 경로": again,
              "새 API 설정 볼륨 이름": "field-api-2", "새 worker 설정 볼륨 이름": "field-worker-2"}
    with Site(pc3=True, hide=self.hidden) as t:
        t.no("first use after a renewal", "NB-154", {**values, "S13이면 first, S14 뒤면 renewed": "first"}, "USE를 확인하세요")
        record(dict(batch, nodes=[dict(row, targetChannelVersion=row["targetChannelVersion"] + 1) for row in batch["nodes"]]))
        t.no("channels not switched", "NB-154", values, "USE를 확인하세요")
        record(dict(batch, nextControlCertificateSHA256="6" * 64))
        t.no("another server certificate", "NB-154", values, "USE를 확인하세요")
        record(batch)
        t.ok("NB-154", values, "SERVER_CONFIG_READY", limit=240)
        # A missing device without a signed, closed departure: a smaller count alone is never accepted.
        text = __import__("terminal").BLOCKS["NB-155"]["text"]
        part = text[text.index("q() { docker"):text.index("docker run --rm --log-driver=none --pull=never --network none")]

        def gate(kind, *more):
            return "\n".join((f'( start || exit\ncd "${{REPO:?}}"; TENANT={r.tenant} GATE={kind}\n{part}', *more, "echo FLEET $EXPECT\n)"))
        fleet = gate("closed")
        code, out, _ = t.paste(fleet)
        assert code == 2 and "saintvision-control-plane가 켜져 있습니다" in out and "FLEET" not in out, out[-500:]
        note("REFUSED", "NB-155", "a server still running")
        docker("stop", "saintvision-control-plane")
        code, out, _ = t.paste(fleet)
        assert code == 0 and "FLEET 5" in out, out[-500:]
        drained(self, t, gate, rows, batch, record)
        with psycopg.connect(self.site) as c:
            c.execute("SET session_replication_role=replica")
            c.execute("UPDATE inv.node_channels SET enabled=false WHERE tenant_id=%s AND node_id=%s", (r.tenant, self.ids["node5"]))
        for tries in ("no renewal package", "no departure on record"):
            code, out, _ = t.paste(fleet)
            assert code == 3 and "DEPARTURE_NOT_PROVED" in out and "FLEET" not in out, out[-500:]
            note("REFUSED", "NB-155", "four nodes,", tries, re.search(r"DEPARTURE_NOT_PROVED .*", out)[0][:160])
            t.no("four nodes, " + tries, "NB-154", {**values, "새 API 설정 볼륨 이름": "field-api-3", "새 worker 설정 볼륨 이름": "field-worker-3"}, "적은 대수로는 넘어가지 않습니다")
            r.put(TRUST / "renewal-package", b"/opt/saintvision/normal-trial")


def drained(self, t, gate, rows, batch, record):
    """The start without the kill switch: only after the switch of a later renewal, and only with nothing assigned or running."""
    tenant = self.r.tenant

    def sql(text, *values):
        with psycopg.connect(self.site) as c:
            c.execute("SET session_replication_role=replica")
            return c.execute(text, values).rowcount

    def refused(label, wanted):
        code, out, _ = t.paste(gate("drained"))
        assert code == 3 and wanted in out and "FLEET" not in out, (label, code, out[-700:])
        note("REFUSED", "NB-155", "drained,", label)
    refused("the first renewal", "the first renewal keeps the closed gate")
    later = [dict(row, targetChannelVersion=row["targetChannelVersion"] + 5) for row in batch["nodes"]]
    end = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    record(dict(batch, nodes=later, overlapExpiresAt="2026-01-01T00:00:00Z"))
    refused("after the overlap", "the overlap has ended")
    record(dict(batch, nodes=later, overlapExpiresAt=end, recoveryEpoch="00000000-0000-4000-8000-000000000000"))
    refused("another recovery epoch", "another founding or epoch")
    record(dict(batch, nodes=later, overlapExpiresAt=end))
    with psycopg.connect(self.site) as c:
        assigned = [r[0] for r in c.execute("SELECT ctid::text FROM inv.project_nodes WHERE tenant_id=%s AND enabled", (tenant,))]
        was = c.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone()[0]
    assert assigned, "the site has assignments to take away"
    refused("still assigned", "비어 있지 않거나")
    assert sql("UPDATE inv.project_nodes SET enabled=false WHERE tenant_id=%s AND enabled", tenant) == len(assigned)
    busy = "docker exec saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -c \"SET lock_timeout='1s'; UPDATE inv.project_nodes SET enabled=true\" && echo ASSIGNED_ANYWAY || echo ASSIGNMENT_WAITS"
    for switch in (True, False):
        sql("UPDATE inv.tenant_controls SET kill_switch=%s WHERE tenant_id=%s", switch, tenant)
        code, out, _ = t.paste(gate("drained", busy))
        assert code == 0 and "FLEET 5" in out and "ASSIGNMENT_WAITS" in out and "ASSIGNED_ANYWAY" not in out, out[-900:]
        with psycopg.connect(self.site) as c:
            assert c.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone()[0] is switch
    code, out, _ = t.paste(gate("closed"))
    assert code == 3 and "FLEET" not in out, out[-500:]
    note("PASS", "NB-155", "drained start condition, assignment locked until the end, kill switch untouched")
    with psycopg.connect(self.site) as c:
        c.execute("SET session_replication_role=replica")
        c.execute("UPDATE inv.project_nodes SET enabled=true WHERE tenant_id=%s", (tenant,))
        c.execute("UPDATE inv.tenant_controls SET kill_switch=%s WHERE tenant_id=%s", (was, tenant))
    record(batch)
