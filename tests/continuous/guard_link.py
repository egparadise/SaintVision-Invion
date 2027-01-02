"""Hosted trial only. The registry contains hashes from field documents, never trial-authored templates."""
import hashlib
import json
import os
from pathlib import Path

PINS={
    "footprint.py":"a4abf3bd1d9e2f323eb614883806997f7924b533e26ce515c963fb32b99315a8",
    "rehearsal-allow.json":"76e345c2f0fb99b32517491a64e7609eb25fda21d0f9e57590f19a19e67398ba",
    "test_footprint.py":"3a28a51ed0946e9c33a7922faf2e039fc7872cfe318da547a25947172b2a3e80",
}
def check(ok):
    if not ok:raise ValueError("guard input mismatch")

def verify(folder):
    for name,pin in PINS.items():
        check(hashlib.sha256((folder/name).read_bytes()).hexdigest()==pin)

def create(report):
    root=Path(__file__).resolve().parent
    verify(root)
    import footprint
    raw=(root/"official.json").read_bytes()
    check(hashlib.sha256(raw).hexdigest()==json.loads((root/"input-pins.json").read_bytes())["official"])
    known=json.loads(raw)
    check(bool(known))
    return footprint.Guard(known,root/"rehearsal-allow.json",out=report)

def register(guard,root):
    import footprint
    # The publication index binds each shipped command to its bytes, independently of eligibility.
    raw=(root/"guard-blocks.json").read_bytes()
    check(footprint.sha(raw)==json.loads((root/"input-pins.json").read_bytes())["guardBlocks"])
    rows=json.loads(raw)
    check(rows and set(json.loads((root/"pins.json").read_bytes()))<=set(rows))
    seen=set()
    for name,(label,pin) in rows.items():
        path=root/name
        check(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink())
        raw=path.read_bytes()
        check(footprint.sha(raw)==pin)
        if pin in seen:continue
        seen.add(pin)
        if pin not in guard.blocks.known and pin not in guard.blocks.standins:
            guard.violation("action","pc3","unregistered "+label,("changed",))
            continue
        guard.blocks.add(label,raw.decode("utf8"))
    check(guard.blocks.rows)

def seal(guard,ctx,ids,releases):
    check(set(ids)==set(releases)=={"pc1","pc2","pc4","pc5","ubuntu24"})
    guard.attach(ctx)
    guard.seal(ids,{pc:"ubuntu:"+version for pc,version in releases.items()})
