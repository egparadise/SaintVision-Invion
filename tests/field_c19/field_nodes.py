"""pytest plugin: the measured founding, with nodes 1-4 created, started and observed by pasted blocks."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import founding_linux
from founding_linux import Linux, docker, TRUST, digest, canonical
from common import PRIVATE, REPO, Site, note, run

measured = Linux.node, Linux.documents, Linux.small_job
MODE = "이 PC의 자리"
SLOTS = "node1, node2, node3, node4 중 " + MODE
CID = "NB-150이 낸 컨테이너 번호 64자"
PY = "승인된 Python의 절대 경로"
TOOLS = "root 소유의 후보 tools 폴더"


def documents(self, doc, cli, leaves):
    self.founding = measured[1](self, doc, cli, leaves)
    return self.founding


def prepare(self, doc):
    import sys
    import node_signed_layout as layout
    from lan_pki import private_pem
    work = Path("/root/field-nodes")
    work.mkdir(mode=0o700)
    self.field = dict(work=work, cid={})
    python = sys.executable
    with Site() as t:
        argv = {"승인된 노드 이미지의 sha256: ID": self.node_image, "새로 만들 보호 폴더의 절대 경로": work / "argv"}
        before = docker("ps", "-aq")
        t.ok("NB-148a", argv, "NODE_ARGV_READY")
        assert docker("ps", "-aq") == before
        t.no("existing folder", "NB-148a", argv, "아직 없는", 2)
        t.no("missing image", "NB-148a", {**argv, "승인된 노드 이미지의 sha256: ID": "sha256:" + "1" * 64,
                                         "새로 만들 보호 폴더의 절대 경로": work / "argv2"})
        import founding_prepare as prep
        prep.observed_layout((work / "argv/argv.json").read_bytes())
        assert digest((work / "argv/inv-node").read_bytes()) == doc["members"]["node1"]["executable"]
    with Site(pc3=True) as t:
        out = t.ok("NB-149", {"창설 원문 파일의 절대 경로": self.founding, "admin.dsn이 있는 보호된 상태 폴더의 절대 경로": self.state,
                              "새로 만들 보호 폴더의 절대 경로": work / "bundles"}, "NODE_BUNDLES_READY")
        sums = {m[2]: m[1] for m in re.finditer(r"([0-9a-f]{64})  (node\d)\.tar", out)}
        assert len(sums) == 5
    for slot in ("node1", "node2", "node3", "node4"):
        self.servers[slot].server_close()
        key = work / (slot + "-key.pem")
        self.r.put(key, private_pem(self.keys[slot]))
        values = {SLOTS: slot, "옮겨 온 묶음 파일의 절대 경로": work / "bundles" / (slot + ".tar"),
                  "PC3 화면에서 적은 이 묶음의 해시": sums[slot], "이 PC에서 만든 node-key.pem의 절대 경로": key,
                  "이 PC의 public 폴더에 있는 자리.argv.json의 절대 경로": self.public / (slot + ".argv.json"),
                  "승인된 노드 이미지의 sha256: ID": self.node_image, "서버 설정과 같은 실행 프로필 이름": "lan-test-v1",
                  "승인된 작업 이미지의 sha256: ID": self.job_image, "작업 이미지 안의 실행 파일 절대 경로": "/probe",
                  "이 노드의 limits.json 절대 경로. 쓰지 않으면 none": "none", TOOLS: REPO / "tools",
                  "정지 운영자 공개키 operator.pub의 절대 경로": TRUST / "operator.pub",
                  "PC5 화면에서 적은 정지 운영자 지문 64자": (TRUST / "operator.spki-sha256").read_text().strip(), PY: python}
        with Site() as t:
            if slot == "node1":
                home = Path("/srv/saintvision-node/node1")
                t.no("bundle hash", "NB-150", {**values, "PC3 화면에서 적은 이 묶음의 해시": "0" * 64}, "묶음의 해시", 2)
                t.no("another slot", "NB-150", {**values, SLOTS: "node2"}, "파일 목록", 2)
                other = work / "other-key.pem"
                self.r.put(other, private_pem(self.keys["node2"]))
                t.no("another key", "NB-150", {**values, "이 PC에서 만든 node-key.pem의 절대 경로": other}, "짝이 아닙니다", 2)
                altered = work / "altered.argv.json"
                self.r.put(altered, (self.public / "node1.argv.json").read_bytes().replace(b"/state/peer", b"/config/peer"))
                t.no("other path arguments", "NB-150", {**values, "이 PC의 public 폴더에 있는 자리.argv.json의 절대 경로": altered}, "경로 인자가 다릅니다")
                assert not home.exists() and not docker("ps", "-aq", "--filter", "name=saintvision-nod_")
            out = t.ok("NB-150", values, "NODE_CREATED")
            cid = re.search(r"NODE_CREATED node\d \S+ ([0-9a-f]{64})", out)[1]
            self.field["cid"][slot] = cid
            base = Path("/srv/saintvision-node") / slot
            start = {SLOTS: slot, CID: cid, TOOLS: REPO / "tools", PY: python}
            if slot == "node1":
                t.no("second time", "NB-150", values, "이미 있습니다", 2)
                t.no("no signed layout", "NB-152", start, "절대 경로의 파일이 아닙니다")
            sign(self, doc, slot, cid, base, layout)
            if slot == "node1":
                recorded = base / "worker/founding-argv.json"
                right = recorded.read_bytes()
                recorded.write_bytes(right.replace(b"client-ca.pem", b"other-ca.pem"))
                t.no("path arguments differ", "NB-152", start, "켜지 않았습니다")
                recorded.write_bytes(right)
                signature = base / "config/transition-layout/layout.sig"
                good = signature.read_bytes()
                signature.write_bytes(bytes(64))
                t.no("wrong signature", "NB-152", start, "verification failed")
                signature.write_bytes(good)
                assert docker("inspect", "--format", "{{.State.Status}}", cid) == "created"
            t.ok("NB-152", start, "NODE_STARTED")
            if slot == "node1":
                t.no("started twice", "NB-152", start, "한 번도 켜지 않은", 2)
    self.r.mark("four nodes started by blocks")


def sign(self, doc, slot, cid, base, layout):
    """Stands in for the layout command its owner is still building (NB-151)."""
    entry, gid = layout.inspect_projection(cid)
    shape = dict(image=entry["Image"], config=entry["Config"], host=entry["HostConfig"], mounts=entry["Mounts"])
    sock = "/var/run/docker.sock"
    raw = canonical(dict(purpose=layout.PURPOSE, tenant=self.r.tenant, epoch=self.r.epoch, node=self.ids[slot], generation=1,
                         expires=doc["expires"], image=self.node_image, configSource=str(base / "config"),
                         stateSource=str(base / "config/state"), containerSpec=digest(canonical(shape)),
                         socket=dict(group=gid, source=sock, target=sock, writable=True),
                         cpuArgs=dict(profile="lan-test-v1", image=self.job_image, executable="/probe")))
    home = base / "config/transition-layout"
    home.mkdir()
    os.chown(home, 0, 1000)
    home.chmod(0o750)
    for name, value in (("layout.json", raw), ("layout.sig", self.r.operator.sign(layout.DOMAIN + raw))):
        self.r.put(home / name, value)
        os.chown(home / name, 0, 1000)
        (home / name).chmod(0o440)


def node(self, slot, doc, nonce):
    import sys
    if not hasattr(self, "field"):
        prepare(self, doc)
    seen = self.field["work"] / "seen"
    if slot == "node5":  # the Windows PC has its own start command
        raw = measured[0](self, slot, doc, nonce)
        (seen / (self.ids[slot] + ".json")).write_bytes(raw)
        with Site(pc3=True) as t:
            values = {"창설 원문 파일의 절대 경로": self.founding, "admin.dsn이 있는 보호된 상태 폴더의 절대 경로": self.state,
                      "옮겨 온 관측 다섯 개만 있는 폴더의 절대 경로": seen}
            extra = seen / "extra.json"
            extra.write_bytes(b"{}")
            t.no("six files", "NB-153b", values)
            extra.unlink()
            t.ok("NB-153b", values, "OBSERVATIONS_READY 5")
        return raw
    seen.mkdir(mode=0o700, exist_ok=True)
    with Site() as t:
        values = {SLOTS: slot, CID: self.field["cid"][slot], "PC3의 challenge.json에 있는 nonce 64자": nonce,
                  "관측을 둘 보호 폴더의 절대 경로": seen, PY: sys.executable}
        t.ok("NB-153a", values, "NODE_OBSERVED")
    raw = (seen / (self.ids[slot] + ".json")).read_bytes()
    assert raw == canonical(json.loads(raw))
    return raw


def small_job(self):
    measured[2](self)
    from field_after import after
    after(self)
    note("nodes PASS")


Linux.node, Linux.documents, Linux.small_job = node, documents, small_job
