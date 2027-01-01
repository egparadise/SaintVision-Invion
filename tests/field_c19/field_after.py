"""After the founding is complete: resources, project, a new server configuration, and the read-only blocks."""
import json
import os
from pathlib import Path
import re
import shutil
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from common import PRIVATE, REPO, Site, note, run
from founding_linux import docker, TRUST, canonical, private_pem

CHECK = ["--check"]


def rid(prefix, n):
    return prefix + "_" + "0" * 24 + "%02d" % n


def after(self):
    r, work = self.r, self.field["work"]
    tenant, project = r.tenant, rid("prj", 1)
    with psycopg.connect(r.owner) as c:
        c.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (tenant, project))
    with psycopg.connect(r.owner) as c:
        assert c.execute("SELECT count(*) FROM inv.resources WHERE tenant_id=%s", (tenant,)).fetchone() == (0,)
    resources = {slot: dict(cpu=rid("res", 10 + i), memory=rid("res", 20 + i)) for i, slot in enumerate(self.ids)}
    with Site(pc3=True, hide=[conninfo_to_dict(r.owner)["password"]]) as t:
        def capacity(slot):
            return {"capacity 또는 limits": "capacity", "조직 UUID": tenant, "노드 ID": self.ids[slot],
                    "지금 서버의 ca.pem 절대 경로": self.state / "ca.pem", "지금 서버의 control-cert.pem 절대 경로": self.state / "control-cert.pem",
                    "지금 서버의 control-key.pem 절대 경로": self.state / "control-key.pem",
                    "새 CPU 자원 번호 res_. limits면 none": resources[slot]["cpu"], "밀리코어. limits면 none": "1000",
                    "새 메모리 자원 번호 res_. limits면 none": resources[slot]["memory"], "바이트. limits면 none": str(1 << 30),
                    "그 노드의 limits.json 사본. capacity면 none": "none", "서버의 실행 프로필 JSON. capacity면 none": "none"}
        t.no("above the real capacity", "NB-159", {**capacity("node1"), "밀리코어. limits면 none": "9000000"}, "ABOVE_CAPACITY", 2, CHECK, dsn=r.owner)
        for slot in self.ids:
            out = t.ok("NB-159", capacity(slot), '"blocked": false', CHECK, dsn=r.owner)
            code = re.search(r'"confirm": "([0-9a-f]{24})"', out)[1]
            t.ok("NB-159", capacity(slot), '"applied": true', ["--apply", "--confirm", code, "--reason", "field block check"], dsn=r.owner)

        def assign(node="none", cpu="none", memory="none"):
            return {"조직 UUID": tenant, "프로젝트 번호 prj_": project, "배정할 노드 ID. 한도만 넣으면 none": node,
                    "프로젝트의 총 밀리코어. 배정만 하면 none": cpu, "프로젝트의 총 바이트. 배정만 하면 none": memory,
                    "결과 저장 한도 바이트. 바꾸지 않으면 none": "none"}
        t.no("nothing to change", "NB-160", assign(), "하나도 적지 않았습니다", 2, CHECK)
        t.no("half a limit", "NB-160", assign(cpu="1000"), "함께 숫자로", 2, CHECK)
        for values in [assign(node=n) for n in self.ids.values()] + [assign(cpu="5000", memory=str(5 << 30))]:
            out = t.no("check shows a change", "NB-160", values, "", 1, CHECK, dsn=r.owner)
            code = re.search(r'"confirm"[^"]*"([^"]+)"', out)[1]
            t.ok("NB-160", values, "", ["--apply", "--confirm", code, "--reason", "field block check"], dsn=r.owner)
            t.ok("NB-160", values, "", CHECK, dsn=r.owner)
    configure(self, tenant, project, resources)


def configure(self, tenant, project, resources):
    r, work = self.r, self.field["work"]
    home = work / "config"
    home.mkdir(mode=0o700)
    profile = dict(version="lan-test-v1", images=[self.job_image], executables=["/probe"])

    def tls(root):
        return dict(ca_file=root + "/ca.pem", certificate_file=root + "/control-cert.pem", key_file=root + "/control-key.pem")

    def worker_tls(root):
        return dict(ca_file=root + "/worker-ca.pem", certificate_file=root + "/worker-cert.pem", key_file=root + "/worker-key.pem")
    api, base = "/run/saintvision", "/var/lib/saintvision/"
    targets = [dict(workingRoot=base + "working", nodeId=self.ids[s], resources=resources[s], profile=profile, policyVersion="policy-v1",
                    signingKeyFile=api + "/signer.pem", tls=tls(api)) for s in self.ids]
    config = dict(identity=dict(tenant_id=tenant, issuer=r.jwt.issuer, audience=r.jwt.audience, client_ids=["synthetic-web"],
                                jwks_file=api + "/jwks.json"),
                  allowedOrigins=["https://web.invalid"],
                  approvalLogin=dict(portalOrigin="https://web.invalid", receiptKeyFile=api + "/product.pem"),
                  workspace=dict(targets[0], destinations=targets[1:], snapshotObjectRoot=base + "objects", restoreRoot=base + "restore"))
    worker = dict(tenantId=tenant, tls=worker_tls("/run/saintvision-worker"), outputRoot=base + "objects")
    for name, data in (("api.json", canonical(config)), ("worker.json", canonical(worker)), ("jwks.json", r.jwt.path.read_bytes()),
                       ("product.pem", private_pem(r.product))):
        r.put(home / name, data)
    dsn_file = work / "runtime.dsn"
    docker("exec", "saintvision-postgres", "createdb", "-U", "postgres", "saintvision")
    name = conninfo_to_dict(r.owner)["dbname"]
    docker("exec", "saintvision-postgres", "bash", "-c", f"set -o pipefail; pg_dump -U postgres {name} | psql -q -U postgres -d saintvision -v ON_ERROR_STOP=1 >/dev/null")
    runtime = make_conninfo(r.runtime, host="saintvision-postgres", port=5432, dbname="saintvision")
    r.put(dsn_file, runtime.encode())
    image = docker("image", "inspect", "--format", "{{.Id}}", "founding-api:trial")
    values = {"창설 원문 파일의 절대 경로": self.founding, "창설에 쓴 상태 폴더의 절대 경로": self.state,
              "S4 설정 폴더를 복사해 노드 번호를 고친 새 폴더의 절대 경로": home, "실행용 접속 문자열 파일의 절대 경로": dsn_file,
              "승인된 backend 이미지의 sha256: ID": image, "새 API 설정 볼륨 이름": "field-api-1", "새 worker 설정 볼륨 이름": "field-worker-1"}
    with Site(pc3=True, hide=[conninfo_to_dict(r.runtime)["password"]]) as t:
        stale = work / "stale"
        shutil.copytree(home, stale)
        stale.chmod(0o700)
        text = (stale / "api.json").read_bytes()
        (stale / "api.json").write_bytes(text.replace(self.ids["node3"].encode(), rid("nod", 99).encode()))
        t.no("an old node in api.json", "NB-154", {**values, "S4 설정 폴더를 복사해 노드 번호를 고친 새 폴더의 절대 경로": stale}, "창설하지 않은 노드")
        t.ok("NB-154", values, "SERVER_CONFIG_READY", limit=240)
        t.no("existing volumes", "NB-154", values, "이미 있는 볼륨", 2)
    for folder in ("working", "objects", "restore"):
        path = Path(base) / folder
        path.mkdir(parents=True, exist_ok=True)
        os.chown(path, 65532, 65532)
        path.chmod(0o700)
    docker("rm", "saintvision-control-plane")
    binds = [x for f in ("working", "objects", "restore") for x in ("--mount", f"type=bind,source={base}{f},target={base}{f}")]
    docker("run", "-d", "--name", "saintvision-control-plane", "--network", "founding", "--publish", "127.0.0.1:8080:8080",
           "--mount", "type=volume,source=field-api-1,target=/run/saintvision,readonly", *binds, "-e", "INV_API_CONFIG=/run/saintvision/api.json",
           "-e", "INV_RUNTIME_DSN", "-e", "INV_RECOVERY_EPOCH", "founding-api:trial",
           env=dict(os.environ, INV_RUNTIME_DSN=runtime, INV_RECOVERY_EPOCH=r.epoch))
    import httpx
    with httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False, timeout=5) as api_client:
        for _ in range(100):
            try:
                health = api_client.get("/healthz")
                break
            except httpx.TransportError:
                time.sleep(0.3)
        else:
            raise AssertionError("server with the founded configuration did not start")
        note("OK founded configuration serves", health.status_code, "readyz", api_client.get("/readyz").status_code)
    with psycopg.connect(make_conninfo(r.owner, dbname="saintvision")) as c:
        linked = c.execute("SELECT count(*) FROM inv.business_node_links WHERE tenant_id=%s", (tenant,)).fetchone()[0]
        states = c.execute("SELECT status,count(*) FROM inv.nodes n JOIN inv.node_channels k USING(tenant_id,node_id) WHERE n.tenant_id=%s AND k.enabled GROUP BY 1", (tenant,)).fetchall()
    note("FACT linked", linked, "states", states)
    with Site(pc3=True) as t:
        match = {"조직 UUID": tenant, "프로젝트 번호 prj_": project}
        if linked == 5:
            t.ok("NB-161", match, "WORKSPACE_MATCHES 5 nodes 5")
        else:
            t.no("unlinked nodes", "NB-161", match, "이어지지 않음")
        with psycopg.connect(make_conninfo(r.owner, dbname="saintvision")) as c:
            c.execute("UPDATE inv.resources SET resource_id=%s WHERE resource_id=%s", (rid("res", 77), resources["node4"]["cpu"]))
        t.no("resource number differs", "NB-161", match, "자원 번호가 서버 설정과 다름")
