"""The stop record goes to PC5 and its signature comes back as pasted lines: NB-258a, NB-258c, NB-136d. Synthetic record only."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from common import REPO, SHA, Site, note
from terminal import where

sys.path.insert(0, str(REPO / "tools"))
import node_writer_evidence as product  # noqa: E402

OUT, MOVE = Path("/root/stop-out"), Path(os.environ["MOVE"])
TRUST = Path("/etc/saintvision/node-transition-approval")
TENANT, EPOCH = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def put(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)


def make():
    now = datetime.now(timezone.utc)
    row = lambda c: [c * 64, "exited", 0, False, False, "2027-01-01T00:00:00.1Z", "2027-01-01T01:00:00.2Z", 0, "no"]  # noqa: E731
    doc = dict(purpose=product.window.PURPOSE, tenant=TENANT, epoch=EPOCH, expires=(now + timedelta(minutes=58)).isoformat(),
               writers={product.API: row("a"), product.WORKER: row("b"), product.OBSERVER: row("c")},
               logins=["synthetic_login_%02d" % n for n in range(12)])
    raw = product.canonical(doc)
    product.checked(raw)
    OUT.mkdir(mode=0o700)
    put(OUT / "stopped.json", raw)
    pin = hashlib.sha256(raw).hexdigest()
    pc3, values = Site(), {"NB-136b의 OUT": OUT, "NB-136b가 낸 해시": pin}
    pc3.no("another record", "NB-258a", {**values, "NB-136b가 낸 해시": "0" * 64}, "원문 해시가 다릅니다")
    pc3.no("no record", "NB-258a", {**values, "NB-136b의 OUT": "/root/none"}, "파일이 아닙니다")
    shown = pc3.ok("NB-258a", values, "위 줄까지")
    lines = re.search(r"아래 줄부터\n(.*?)\n----- 위 줄까지", shown, re.S)[1]
    assert all(re.fullmatch(r"[A-Za-z0-9+/=]{1,76}", x) for x in lines.split("\n")), lines[:200]
    (MOVE / "lines").write_text(lines)
    (MOVE / "pin").write_text(pin)
    (MOVE / "stopped.json").write_bytes(raw)  # the next runner stands in for the same PC3
    note("FACT record", len(raw), "bytes in", lines.count("\n") + 1, "lines")


def place():
    raw, pin, sig = (MOVE / "stopped.json").read_bytes(), (MOVE / "pin").read_text(), (MOVE / "sig").read_text().strip()
    OUT.mkdir(mode=0o700)
    put(OUT / "stopped.json", raw)
    TRUST.mkdir(mode=0o700, parents=True)
    for name in ("operator.pub", "operator.spki-sha256"):
        put(TRUST / name, (MOVE / name).read_bytes())
    pc3 = Site(pc3=True)
    values = {"NB-136b의 OUT": OUT, "NB-136b가 낸 해시": pin, "STOP_SIGNATURE 뒤의 88자": sig}
    install = {"조직 UUID": TENANT, "복구 세대 UUID": EPOCH, "NB-136b의 OUT": OUT, "NB-136b가 낸 해시": pin}
    only = lambda: {p.name for p in OUT.iterdir()} == {"stopped.json"}  # noqa: E731
    pc3.no("another record", "NB-258c", {**values, "NB-136b가 낸 해시": "0" * 64}, "원문 해시가 다릅니다")
    pc3.no("one letter short", "NB-258c", {**values, "STOP_SIGNATURE 뒤의 88자": sig[1:]}, "88자")
    assert only()
    pc3.no("no signature yet", "NB-136d", install, "파일이 아닙니다")
    pc3.cut("NB-258c", values)
    assert not (OUT / "stopped.sig").exists()
    wrong = ("B" if sig[0] == "A" else "A") + sig[1:]
    pc3.ok("NB-258c", {**values, "STOP_SIGNATURE 뒤의 88자": wrong}, "STOP_SIGNATURE_PLACED")
    pc3.no("a signature that does not verify", "NB-136d", install)
    pc3.no("another signature is there", "NB-258c", values, "다른 서명이 이미 있습니다")
    (OUT / "stopped.sig").unlink()
    same = Path("/root/same.sig")
    put(same, __import__("base64").b64decode(sig))
    (OUT / "stopped.sig").symlink_to(same)
    pc3.no("a link to the same signature", "NB-258c", values, "보통 파일이 아닙니다", 2)
    (OUT / "stopped.sig").unlink()
    os.link(same, OUT / "stopped.sig")
    pc3.no("a second name of the same file", "NB-258c", values, "보통 파일이 아닙니다", 2)
    same.unlink()
    (OUT / "stopped.sig").chmod(0o644)
    pc3.no("others can read it", "NB-258c", values, "보통 파일이 아닙니다", 2)
    (OUT / "stopped.sig").unlink()
    pc3.ok("NB-258c", values, "STOP_SIGNATURE_PLACED")
    pc3.ok("NB-258c", values, "STOP_SIGNATURE_PLACED")
    assert (OUT / "stopped.sig").stat().st_mode & 0o777 == 0o600
    pc3.ok("NB-136d", install, "STOP_EVIDENCE_READY writers=3")


with where():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0 and not OUT.exists() and len(SHA) == 40
    dict(make=make, place=place)[sys.argv[1]]()
    note("stop", sys.argv[1], "PASS")
