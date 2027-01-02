"""Synthetic one-shot handoff only. No shell, private key, network, or field installation."""
import json
import os
import re
import stat
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from uuid import UUID
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from node_transition_approval import NODE, HEX, digest, require, secure, unique
import node_finalization_release as release

BOOT = "saintvision/node-host-boot/v1"
PINS = {"10c": "2d68b7e50463e33a36b427ee96b77a1203840e497872486f3d0c8a05d8e46b26",
        "142c": "edcfbe3b19995699b62087b34ca5b3cebeebc6084eea0f172b0f79a416274077"}
utc = lambda: datetime.now(timezone.utc)


def stamp(value):
    result = datetime.fromisoformat(value)
    require(result.tzinfo == timezone.utc, "UTC required")
    return result


def snapshot(path):
    try:
        return _snapshot(path)
    except FileNotFoundError:
        raise ValueError("file missing") from None


def _snapshot(path):
    secure(path.parent)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and
            stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 32768, "unsafe file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        raw = stream.read(32769)
        after = os.fstat(stream.fileno())
    def identity(row):
        return (row.st_dev,row.st_ino,row.st_ctime_ns,row.st_size,row.st_mode,row.st_nlink)
    require(identity(info)==identity(after)==identity(path.lstat()), "file changed")
    require(len(raw) == info.st_size, "size changed")
    return raw, info.st_dev, info.st_ino, info.st_ctime_ns


def document(raw, ending):
    body = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(body, dict) and release.canonical(body) + ending == raw, "noncanonical")
    return body


def room(folder, kinds):
    if os.path.lexists(folder):
        secure(folder)
        for prefix,suffix in kinds:
            names = list(folder.glob(prefix+"-*."+suffix))
            require(len(names)<32, "boot file limit")
            for name in names:
                require(re.fullmatch(prefix+r"-[a-f0-9]{64}\."+suffix,name.name), "bad name")
                snapshot(name)


def before_request(base,slot,*,controller,history):
    require(re.fullmatch(r"node[1-4]",slot), "slot")
    check_history(history)
    folder=base/"boot-relay"/slot
    if controller:
        room(folder,[("received","json"),("grant","json")])
    else:
        room(folder,[("request","json"),("grant","json"),("grant","sig")])


def check_history(history):
    require(type(history) is tuple and len(history)<3 and all(
        status=="unsigned-unexecuted" for status in history), "stop and report")


class Wait:
    def __init__(self, base, slot, scope, pin, reference, *, boot):
        require(re.fullmatch(r"node[1-4]", slot) and HEX.fullmatch(pin) and HEX.fullmatch(reference), "inputs")
        self.slot, self.scope, self.boot = slot, dict(scope), boot
        self.base, self.pin, self.reference = base, pin, reference
        self.start, self.mono = utc(), time.monotonic()
        self.previous, self.seen, self.closed = {}, {}, False
        self.trust = base / "node-transition-approval"
        self.key = self.public()
        require(secure(base / "sv-approval" / "slot").read_bytes() in (slot.encode(),slot.encode()+b"\n"), "wrong slot")
        if boot:
            self.home = base / "boot-relay" / slot
            self.fixed = self.home / ("request-" + reference + ".json")
        else:
            release.validate_scope(scope)
            self.home = base / "s14-files" / scope["batch"] / "finalize"
            self.fixed = self.home / "commit-receipt.json"
        self.original = snapshot(self.fixed)
        require(digest(self.original[0]) == reference, "original digest")
        if boot:
            target = document(self.original[0], b"\n")
            require(set(target) == {"node","tenant","epoch","container","layout","host","certificate","policy","previous"}
                    and set(scope) == {"node","tenant","epoch","container"} and NODE.fullmatch(target["node"])
                    and all(str(UUID(target[k])) == target[k] for k in ("tenant","epoch"))
                    and all(HEX.fullmatch(target[k]) for k in ("container","layout","host","certificate","policy"))
                    and (target["previous"] is None or HEX.fullmatch(target["previous"]))
                    and all(target[k] == v for k,v in scope.items()), "target")
            room(self.home,[("grant","json"),("grant","sig")])
            self.requested = self.fixed.stat().st_mtime
            for name, item in self.files().items():
                if name.endswith(".json"):
                    require(stamp(document(item[0], b"\n")["expires"]) <= self.start, "existing grant")
                else:
                    require((self.home / (name[:-4]+".json")).exists(), "orphan signature")
                self.previous[name] = item
        else:
            require(not self.files(), "existing permit")
        self.current()

    def public(self):
        key = ser.load_pem_public_key(snapshot(self.trust / "operator.pub")[0])
        require(isinstance(key, Ed25519PublicKey), "operator")
        der = key.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
        require(digest(der) == self.pin == snapshot(self.trust / "operator.spki-sha256")[0].decode().strip(), "pin")
        return key

    def files(self):
        names = {}
        for p in secure(self.home).iterdir():
            if self.boot and p.name.startswith("grant-"):
                require(re.fullmatch(r"grant-[a-f0-9]{64}\.(json|sig)", p.name), "unexpected name")
            elif self.boot or p.name not in ("permit.json","permit.sig"):
                continue
            names[p.name] = snapshot(p)
        return names

    def current(self):
        require(secure(self.base / "sv-approval" / "slot").read_bytes() in (self.slot.encode(),self.slot.encode()+b"\n"), "wrong slot")
        now = utc()
        age = time.monotonic() - self.mono
        require(abs((now-self.start).total_seconds()-age) < 2 and age < (900 if self.boot else 300), "clock")
        require(snapshot(self.fixed) == self.original, "original changed")
        if self.boot:
            require(0 <= now.timestamp()-self.requested < 900, "request expired")
        self.public()
        return now

    def sample(self):
        now = self.current()
        files = self.files()
        require(all(files.get(k) == v for k,v in {**self.previous,**self.seen}.items()), "replacement")
        fresh = {k:v for k,v in files.items() if k not in self.previous}
        self.seen = fresh
        if not fresh:
            return
        docs = [k for k in fresh if k.endswith(".json")]
        require(len(docs) <= 1 and len(fresh) <= 2, "ambiguous")
        if len(fresh)==2:
            require(len(docs)==1 and docs[0][:-5]+".sig" in fresh, "unpaired")
        if not docs:
            require(not self.boot, "signature before grant")
            return
        name = docs[0]
        raw = fresh[name][0]
        sha = digest(raw)
        require(name == ("grant-"+sha+".json" if self.boot else "permit.json"), "wrong filename")
        grant = document(raw, b"\n" if self.boot else b"")
        end = stamp(grant["expires"])
        require(now < end <= now+timedelta(seconds=305), "expired")
        if self.boot:
            observed = stamp(grant["observed"])
            require(set(grant)=={"purpose","target","observed","expires"} and grant["purpose"]==BOOT
                    and release.canonical(grant["target"])+b"\n" == self.original[0]
                    and observed <= now and timedelta(0)<end-observed<=timedelta(seconds=315)
                    and end-timedelta(seconds=300) >= self.start-timedelta(seconds=5), "wrong grant")
        else:
            require(grant["purpose"]==release.PURPOSE and grant["controlCommit"]==self.reference
                    and stamp(grant["verifiedAt"]) >= self.start-timedelta(seconds=5), "wrong permit")
            release.check_terms(grant,self.scope)
        if len(fresh)==1:
            return
        sig = fresh[name[:-5]+".sig"][0]
        self.key.verify(sig,grant["purpose"].encode("ascii")+b"\0"+raw)
        return sha, end

    def once(self, confirm, dispatch):
        require(not self.closed, "already attempted")
        self.closed = True
        pair = self.sample()
        while not pair:
            time.sleep(.2)
            pair = self.sample()
        sha,end = pair
        action = "10c" if self.boot else "142c"
        prompt = "BOOT FILES DONE + ROUND_STEP_OK" if self.boot else "첫 마감 허가를 놓음"
        require(confirm(self.slot, prompt, sha, end) == "GO "+self.slot, "no owner confirmation")
        source = Path(__file__).with_name("NB-"+action+".bash").read_bytes()
        require(digest(source)==PINS[action], "block changed")
        words = (self.slot,sha,"none") if self.boot else (self.scope["batch"],self.scope["operation"])
        text = source.decode()
        for word in words:
            text,count = re.subn(r"='<[^'\n]+>'", "='"+word+"'", text, count=1)
            require(count==1, "missing input")
        require(self.sample()==pair and utc()<end, "changed or expired")
        return dispatch(action,text)
