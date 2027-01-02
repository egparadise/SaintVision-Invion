"""서명 장비에서 사용자가 직접 시작한다. 공개 파일만, 이미 있는 중계 접속으로만 옮긴다.

gather            S3: 다섯 노드의 공개 파일을 모아 제어 서버에 놓는다
carry             S3~S12: 그때까지 만들어진 창설용 공개 파일을 기다리는 PC로 나른다. 몇 번을 해도 같고, 이미 간 것은 건너뛴다
seal              S12의 백업 바로 다음: 대상과 CA를 보고 한 번 서명해 네 PC에 정기 갱신만 남긴다
observe           S14: 다섯 노드를 새로 관측해 제어 서버에 놓는다. 요청 직전과 반입 직전에 한 번씩
round <묶음 해시>  S14와 그 뒤의 갱신: 계획과 확인서를 놓고, 열고, 설치 전 검사까지 한다
first <묶음 해시>  S14의 첫 갱신만: 설치 영수증, 서버의 커밋, 첫 마감 허가, 마감 증명을 제자리로 나른다. 끝까지 띄워 둔다
boot <node1~node4>  S12의 seal 뒤: 부팅 등록의 요청, 확인, 서명 세 공개 파일만 나른다. 그 PC의 등록이 끝날 때까지 띄워 둔다
scope <install|finalize> <묶음 해시>  둘째 갱신부터: 제어 서버에 등록된 허가 범위를 각 노드에 놓는다
"""
import argparse
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from uuid import UUID

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "tools"), str(BASE / "deploy/lan")]
import node_offline_renewal as regular
import renewal_relay as relay
from node_bootstrap_issuance import read
from node_issuance_authority import append, parse, sign, unlock, verify
from node_offline_renewal import TRUST, canonical, digest, require
from node_transition_approval import HEX, NODE, unique

SLOTS, LINUX, CONTROL = relay.SLOTS, relay.SLOTS[:-1], "node3"
SEAL = b"saintvision/renewal-scope/v1\0"
LIMIT = 1 << 20
PAUSE = 3
PAPERS = {"request.json": "request.json", "response.json": "response.json", "confirmation.json": "approval.json"}
FIRST = {"receipt": "설치 영수증", "proof": "마감 증명", "commit": "서버의 커밋", "permit": "첫 마감 허가"}
PLAN = {"plan.json": ("node3", ["node2", "node5"]), "legacy.json": ("node3", ["node2", "node5"]), "use01b.json": ("node3", ["node2", "node5"]),
        "plan-signatures.json": ("node5", ["node2", "node3"])}
# 창설 때 한 PC가 만들고 다른 PC가 읽는 공개 파일: 폴더 -> 파일 -> (만드는 자리, 받는 자리). 두 쪽의 표는 같아야 한다
PUBLIC_FLOW = {
    "gateway": {"request.csr": ("node3", ["node2"]), "fullchain.pem": ("node2", ["node3"]), "ca.pem": ("node2", ["node3"])},
    "stop-key": {"operator.pub": ("node5", ["node1", "node2", "node3", "node4"])},
    "mode-key": {"operator.pub": ("node5", ["node3"])},
    "product-key": {"product.pub": ("node3", ["node2", "node5"])},
    "csr-temporary": {"CP.csr": ("node3", ["node2"])},
    "csr-full": {role + ".csr": ("node3", ["node2"]) for role in ("CP", "node1", "node3", "node4", "node5")},
    "transfer-key": {"transfer.pub": ("node5", ["node2"]), "transfer.spki-sha256": ("node5", ["node2"])},
    "history-issued": {"history.json": ("node2", ["node3"])},
    "mode-enable": {"enable.json": ("node3", ["node5"]), "enable.sig": ("node5", ["node3"])},
    "screen": {"auth-config.js": ("node3", ["node5"])},
}
FLOW = {
    **PUBLIC_FLOW,
    "installation": {"installation.json": ("node3", ["node2", "node5"]), "installation.sha256": ("node3", ["node2", "node5"]),
                     "inventory.json": ("node3", ["node5"]), "installation.sig": ("node5", ["node2", "node3"]), "chain.pem": ("node2", ["node3"])},
    "history-temporary": {"history.json": ("node2", ["node3"])},
    "plan-temporary": {**PLAN, "CP.pem": ("node2", ["node3"])},
    "closure": {"closure.json": ("node2", ["node3"])},
    "history-full": {"history.json": ("node2", ["node3"])},
    "plan-full": {**PLAN, **{role + ".pem": ("node2", ["node3"]) for role in ("CP", "node1", "node2", "node3", "node4", "node5")}},
    "bundles": {slot + ".tar": ("node3", [slot]) for slot in ("node1", "node2", "node4", "node5")},
    "limits": {slot + ".json": ("node3", [slot]) for slot in ("node1", "node2", "node4", "node5")},
}
NODE5 = ["node5.csr", "node5.json", "node5.argv.json", "bootstrap.pub", "bootstrap.spki-sha256", "transfer.pub", "transfer.spki-sha256"]


def public(raw):
    require(0 < len(raw) <= 65536 and b"PRIVATE KEY" not in raw.upper() and b"AGE-SECRET-KEY" not in raw.upper(), "공개 파일이 아닙니다")
    return raw


def signature64(raw):
    value = b64decode(raw, validate=True)
    require(len(value) == 64 and b64encode(value) == raw, "invalid public signature")


def issued_history(raw):
    """Transport schema only. The consumer must replay the signed evidence with the pinned plan."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser
    doc = parse(raw)
    rows = doc["history"]
    require(set(doc) == {"history"} and type(rows) is list and 3 <= len(rows) <= 5, "invalid history")
    fields = set("purpose tenant epoch planId planSha256 operation slot number previous spki nonce expires".split())
    for i, row in enumerate(rows):
        r = row["request"]
        slot = ("root", "issuer")[i] if i < 2 else "CP"
        require(set(row) == {"request", "ack", "result"} and set(r) == fields
                and r["purpose"] == "saintvision/bootstrap-reservation/v1" and r["slot"] == slot
                and type(r["number"]) is int and r["number"] == max(1, i - 1)
                and all(str(UUID(r[k])) == r[k] for k in ("tenant", "epoch", "planId", "operation"))
                and UUID(r["operation"]).version == 4 and (r["operation"] == r["planId"]) == (i < 2)
                and all(r[k] == rows[0]["request"][k] for k in ("tenant", "epoch", "planId", "planSha256"))
                and all(HEX.fullmatch(r[k]) for k in ("planSha256", "spki", "nonce"))
                and r["previous"] == digest(canonical(rows[:i]))
                and datetime.strptime(r["expires"], "%Y-%m-%dT%H:%M:%S.%fZ").isoformat(timespec="microseconds") + "Z" == r["expires"],
                "invalid reservation")
        signature64(row["ack"].encode("ascii"))
        if row["result"] == "spent" and 2 <= i < len(rows) - 1:
            continue
        der = b64decode(row["result"], validate=True)
        cert = x509.load_der_x509_certificate(der)
        require(b64encode(der).decode() == row["result"] and cert.public_bytes(ser.Encoding.DER) == der
                and digest(cert.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)) == r["spki"],
                "invalid public certificate")


def enable_document(raw):
    require(len(raw) <= 16384, "document too large")
    doc = parse(raw)
    fields = set("purpose tenant previousVersion operatorPersonId operatorSubject operatorClientId measurementId "
                 "measurementResultSha256 receiptSpki decisionSha256 reason expires".split())
    require(set(doc) == fields and doc["purpose"] == "saintvision/approval-mode/v1"
            and all(str(UUID(doc[k])) == doc[k] for k in ("tenant", "operatorPersonId", "measurementId"))
            and all(HEX.fullmatch(doc[k]) for k in ("measurementResultSha256", "receiptSpki", "decisionSha256"))
            and all(doc[k] and doc[k].isprintable() for k in ("operatorSubject", "operatorClientId", "reason"))
            and doc["reason"].strip() == doc["reason"] and len(doc["reason"]) <= 300
            and type(doc["previousVersion"]) is int and doc["previousVersion"] >= 0
            and datetime.fromisoformat(doc["expires"]).astimezone(timezone.utc).isoformat() == doc["expires"],
            "invalid approval document")


def screen_config(raw):
    import re
    from render_portal_idp_config import render_auth_config, signing_keys, clean_issuer
    prefix = b"\nwindow.__SAINTVISION_CONFIG__ = "
    doc = json.loads(raw.split(prefix, 1)[1][:-2].decode("ascii"), object_pairs_hook=unique)
    issuer = clean_issuer(doc["issuer"])
    keys = signing_keys(doc["jwks"], "public screen")
    require(re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/realms/[A-Za-z0-9_.-]+", issuer)
            and all(re.fullmatch(r"[A-Za-z0-9_-]+", k[field]) for k in keys
                    for field in (("kid", "n", "e") if k["kty"] == "RSA" else ("kid", "x", "y")))
            and raw == render_auth_config("cutover", issuer, "https://127.0.0.1:18443/callback", keys).encode(),
            "invalid public screen configuration")


def transfer_pair(key, pin):
    from cryptography.hazmat.primitives import serialization as ser
    der = ser.load_pem_public_key(key).public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    require(digest(der).encode() == pin, "transfer pin differs")


def carried(name, file, raw):
    public(raw)
    try:
        return validated(name, file, raw)
    except Exception:
        raise ValueError("invalid handover file") from None


def validated(name, file, raw):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePublicKey
    require(file in FLOW.get(name, {}), "unlisted file")
    if name not in PUBLIC_FLOW:
        return raw
    if file.endswith(".pub"):
        key = ser.load_pem_public_key(raw)
        require(isinstance(key, Ed25519PublicKey) and key.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo) == raw,
                "one public key required")
    elif file.endswith(".csr"):
        csr = x509.load_pem_x509_csr(raw)
        key = csr.public_key()
        valid = isinstance(key, EllipticCurvePublicKey) and isinstance(key.curve, SECP256R1) if name == "gateway" else isinstance(key, Ed25519PublicKey)
        require(valid and csr.is_signature_valid and csr.public_bytes(ser.Encoding.PEM) == raw, "invalid certificate request")
    elif file.endswith(".pem"):
        cert = x509.load_pem_x509_certificate(raw)
        require(cert.public_bytes(ser.Encoding.PEM) == raw and
                cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca == (file == "ca.pem"), "invalid gateway certificate")
    elif file == "transfer.spki-sha256":
        require(len(raw) == 64 and HEX.fullmatch(raw.decode("ascii")), "invalid transfer pin")
    elif file == "history.json":
        issued_history(raw)
    elif file == "enable.json":
        enable_document(raw)
    elif file == "enable.sig":
        signature64(raw)
    elif file == "auth-config.js":
        screen_config(raw)
    else:
        raise ValueError("unknown public file")
    return raw


def loads(raw):
    require(0 < len(raw) <= LIMIT, "답이 이상합니다")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(type(doc) is dict, "답이 이상합니다")
    return doc


def config(*, nodes=True):
    path = TRUST / "relay.json"
    if not nodes and not path.exists():
        path = TRUST / "relay-hosts.json"      # 노드 번호가 생기기 전에는 주소만 있다
    cfg = relay.decode(relay.protected(path).read_bytes())
    require(set(cfg["hosts"]) == set(LINUX), "네 PC의 접속 설정이 필요합니다")
    if nodes:
        require(set(cfg["nodes"]) == set(SLOTS) and len(set(cfg["nodes"].values())) == 5
                and all(NODE.fullmatch(n) for n in cfg["nodes"].values()), "다섯 자리의 노드 번호가 필요합니다")
    return cfg


def call(cfg, slot, *words, data=None, timeout=150):
    command = relay.ssh(cfg["hosts"][slot])
    require(command[-3:] == ["sudo", "-n", relay.ENTRY], "중계 접속이 다릅니다")
    raw = b"" if data is None else canonical(data)
    require(len(raw) <= LIMIT, "너무 큽니다")
    done = subprocess.run([*command[:-3], "sv-round", *words], input=raw, capture_output=True, timeout=timeout)
    if done.returncode:
        why = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line.startswith("refused")]
        raise ValueError(f"{slot} {words[0]}: " + (why[-1][:180] if why else "연결하지 못했거나 거절됐습니다"))
    require(0 < len(done.stdout) <= LIMIT, "답이 이상합니다")
    answer = loads(done.stdout)
    return answer


def everyone(work, slots):
    """All or nothing. Every refusal is shown before stopping."""
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = {slot: pool.submit(work, slot) for slot in slots}
    failed = []
    for slot, job in jobs.items():
        error = job.exception()
        if error is not None:
            failed.append(str(error) if isinstance(error, ValueError) else f"{slot}: {type(error).__name__}")
    for text in failed:
        print("  멈춘 곳:", text, file=sys.stderr)
    require(not failed, "모두 끝나지 않았습니다")
    return {slot: job.result() for slot, job in jobs.items()}


def typed(text, word):
    require(input(f"{text} {word} 를 적으세요: ").strip() == word, "멈췄습니다")


def gather():
    cfg = config(nodes=False)
    found = everyone(lambda slot: call(cfg, slot, "public-send"), LINUX)
    files = {slot: answer["files"] for slot, answer in found.items()}
    require(all(found[slot]["slot"] == slot for slot in LINUX), "자리가 다릅니다")
    home = TRUST / "founding-node" / "public"
    files["node5"] = {name: b64encode(public(read(home / name))).decode("ascii") for name in NODE5}
    answer = call(cfg, CONTROL, "public-receive", data=files)
    print("GATHERED", answer["files"], "파일, 제어 서버의", answer["folder"])
    print("제어 서버에서 확인을 물을 때 적을 해시는 이 화면이 아니라 각 PC의 화면에서 읽으세요.")
    private(TRUST / "handover")


def private(path):
    """Takes over the checked permissions of the folder above it."""
    path.mkdir(exist_ok=True)
    return relay.protected(path)


def receive_public(path, raw):
    # Publish a fully written file without replacing a concurrent arrival.
    tmp = path.with_name(".carry-" + secrets.token_hex(16))
    append(tmp, raw)
    try:
        if os.name == "nt":
            os.rename(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def carry():
    cfg, home = config(nodes=False), private(TRUST / "handover")
    found = {}
    for slot, answer in everyone(lambda slot: call(cfg, slot, "handover-list"), LINUX).items():
        require(answer["slot"] == slot, "wrong handover host")
        found[slot] = answer["sets"]
        for name, files in found[slot].items():
            require(name in FLOW and type(files) is dict and all(
                f in FLOW[name] and (slot == FLOW[name][f][0] or slot in FLOW[name][f][1])
                and HEX.fullmatch(pin) for f, pin in files.items()), "invalid handover list")
    found["node5"] = {name: {f: digest(carried(name, f, read(home / name / f))) for f, (maker, readers) in files.items() if "node5" in (maker, *readers) and os.path.lexists(home / name / f)} for name, files in FLOW.items()}
    if found["node5"]["transfer-key"]:
        transfer_pair(*(read(home / "transfer-key" / file) for file in ("transfer.pub", "transfer.spki-sha256")))
    rows = [(name, f, maker, reader) for name, files in FLOW.items() for f, (maker, readers) in files.items()
            for reader in readers if f in found[maker].get(name, {})]
    wrong = [row for row in rows if found[row[3]].get(row[0], {}).get(row[1], found[row[2]][row[0]][row[1]]) != found[row[2]][row[0]][row[1]]]
    for name, f, maker, reader in wrong:
        print("  서로 다름:", name + "/" + f, maker, "와", reader, file=sys.stderr)
    require(not wrong, "받는 쪽에 내용이 다른 파일이 이미 있습니다. 아무것도 옮기지 않았습니다. 지우지 말고 알려 주세요")
    todo = [row for row in rows if row[1] not in found[row[3]].get(row[0], {})]
    for name, f, maker, reader in todo:
        want = found[maker][name][f]
        raw = read(home / name / f) if maker == "node5" else b64decode(call(cfg, maker, "handover-send", name, f)["files"][f], validate=True)
        require(digest(carried(name, f, raw)) == want, name + "/" + f + ": 옮기는 사이에 바뀌었습니다")
        if reader == "node5":
            receive_public(private(home / name) / f, raw)
            kept = digest(read(home / name / f))
        else:
            kept = call(cfg, reader, "handover-store", name, f, data=dict(files={f: b64encode(raw).decode("ascii")}))["sha256"]
        require(kept == want, name + "/" + f + ": 놓인 파일이 다릅니다")
        print(" ", maker, "→", reader, name + "/" + f, want, flush=True)
    print("CARRIED", len(todo), "파일" if todo else "파일. 새로 옮길 것이 없습니다")
    if todo:
        print("받은 PC는 아직 이 파일을 믿지 않습니다. 안내가 묻는 해시는 만든 PC의 화면에서 읽으세요.")


def seal():
    cfg = config()
    facts = everyone(lambda slot: call(cfg, slot, "facts"), LINUX)
    first = facts["node1"]
    require(all(f["slot"] == slot and f["node"] == cfg["nodes"][slot] and (f["tenant"], f["epoch"]) == (first["tenant"], first["epoch"])
                for slot, f in facts.items()), "네 PC와 서명 장비의 기록이 다릅니다")
    scope = dict(tenant=first["tenant"], epoch=first["epoch"], nodes=cfg["nodes"])
    ca = public(read(TRUST / "issuance/regular" / first["tenant"] / "ca.pem"))
    regular.chain(ca, regular.now())
    body = dict(scope=scope, ca=digest(ca))
    saved = TRUST / "issuance/regular" / first["tenant"] / ("scope-" + digest(canonical(body)) + ".sig")
    print("네 PC에서 창설에만 쓰던 명령을 닫습니다. 되돌리는 명령은 없습니다.")
    print("조직", scope["tenant"], "세대", scope["epoch"])
    for slot in SLOTS:
        print(" ", slot, scope["nodes"][slot])
    print("CA 파일 SHA256", digest(ca), flush=True)
    if not saved.exists():
        typed("첫 갱신 전 백업까지 끝냈고 위 값이 창설 기록과 같으면", "BACKUP DONE")
        append(saved, sign(SEAL, body, unlock(TRUST / "bootstrap" / "encrypted.key")).encode("ascii"))
    signature = read(saved).decode("ascii")
    verify(TRUST, "bootstrap", signature, SEAL + canonical(body))
    done = everyone(lambda slot: call(cfg, slot, "seal", data=dict(scope=scope, ca=b64encode(ca).decode("ascii"), signature=signature)), LINUX)
    require(all(done[slot] == dict(slot=slot, state="renewal-only") for slot in LINUX), "닫힌 것을 확인하지 못했습니다")
    print("RENEWAL ONLY", " ".join(LINUX))


def last_line(raw):
    return relay.decode(public(raw.strip()))


def node5(cfg, kind, nonce, batch):
    if kind == "source":
        from pc5_manager import BASE as volume, manager
        done = subprocess.run([*manager(cfg), "/opt/saintvision/worker", "inspect-source", "--worker-root", volume + "/worker", "--nonce", nonce],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        require(done.returncode == 0, "node5: 관측을 거절했습니다")
        return last_line(done.stdout)
    done = subprocess.run([sys.executable, str(BASE / "tools/pc5_manager.py"), "renew", "inspect-install", batch, "--nonce", nonce],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    require(done.returncode == 0, "node5: 설치 전 검사를 거절했습니다")
    return last_line(read(TRUST / "renewal-node5" / batch / "results" / f"inspect-install-{nonce}.json"))


def collect(cfg, kind, slots, batch=None):
    nonce = secrets.token_hex(32)
    words = [kind, nonce, *([batch] if batch else [])]
    found = everyone(lambda slot: node5(cfg, kind, nonce, batch) if slot == "node5" else call(cfg, slot, "observe", *words), slots)
    require(all(found[slot]["nodeId"] == cfg["nodes"][slot] for slot in slots), "다른 노드가 답했습니다")
    return nonce, call(cfg, CONTROL, "proofs", *words, data={cfg["nodes"][slot]: found[slot] for slot in slots}, timeout=180)


def observe(without):
    cfg = config()
    nonce, answer = collect(cfg, "source", [slot for slot in SLOTS if slot not in without])
    print("OBSERVED", answer["nodes"], "대")
    print("제어 서버의 명령에 넣을 값:")
    print("  관측 폴더", answer["folder"])
    print("  nonce   ", nonce)


def prepare5(batch, papers, files):
    """서명 장비의 노드의 검사 폴더. 새 파일만 만들고, 있으면 같아야 한다."""
    top = TRUST / "renewal-node5"
    for path in (top, top / batch, top / batch / "inspect-install"):
        relay.protected(path.parent)
        path.mkdir(exist_ok=True)
        relay.protected(path)
    wanted = {"batch.json": papers["batch.json"], **files}
    require({p.name for p in path.iterdir()} <= set(wanted), "서명 장비의 노드의 폴더에 다른 파일이 있습니다")
    for name, raw in wanted.items():
        if not (path / name).exists():
            append(path / name, raw)
        require(read(path / name) == raw, "서명 장비의 노드의 폴더에 다른 내용이 있습니다")


def renewal(batch):
    require(HEX.fullmatch(batch), "묶음 해시는 소문자 64자입니다")
    cfg = config()
    packet = call(cfg, CONTROL, "export", batch)
    left = packet.pop("departed", None)      # 이 갱신 도중에 정식으로 이탈한 자리. 보통은 없다
    require(set(packet) == {"first", "approval", "nodes"} and type(packet["first"]) is bool, "답이 이상합니다")
    papers = {name: public(b64decode(text, validate=True)) for name, text in packet["approval"].items()}
    require(set(papers) == {*PAPERS, "batch.json"} and digest(papers["batch.json"]) == batch, "묶음이 다릅니다")
    # 내가 이 PC에서 확인하고 서명한 바로 그 파일이어야 한다.
    operation = parse(papers["request.json"])["request"]["operation"]
    mine = TRUST / "issuance/exchange" / operation
    require(all(read(mine / local) == papers[name] for name, local in PAPERS.items()), "이 PC에서 확인한 갱신이 아닙니다")
    manifest = loads(papers["batch.json"])
    require(digest(canonical([regular.PURPOSE, digest(papers["request.json"]), digest(papers["response.json"])]))[:32] == manifest["batchId"],
            "묶음이 이 확인서의 것이 아닙니다")
    rows = {row["nodeId"]: row["proposalDigest"] for row in manifest["nodes"]}
    slots = [slot for slot in SLOTS if cfg["nodes"][slot] in rows]
    require(len(slots) == len(rows) == len(packet["nodes"]) and (not packet["first"] or len(rows) == 5), "대상 노드가 다릅니다")
    files = {node: {name: public(b64decode(text, validate=True)) for name, text in parts.items()} for node, parts in packet["nodes"].items()}
    require(all(digest(files[node]["rotation.json"]) == value for node, value in rows.items()), "노드 묶음이 다릅니다")
    print("첫 갱신" if packet["first"] else "정기 갱신", operation)
    print("대상", " ".join(slots), "/ 마감 기한", manifest["overlapExpiresAt"])
    gone = [slot for slot in SLOTS if slot not in slots]
    if gone:
        print("빠진 자리", " ".join(gone))
    if left is not None:
        require(left in slots and left != CONTROL and len(slots) > 2, "이탈한 자리가 이상합니다")
        slots.remove(left)
        print("이 갱신 도중에 이탈한 자리", left, "/ 이어 갈 자리", " ".join(slots))
    print("묶음 SHA256", batch, flush=True)
    typed("이 갱신의 계획과 확인서를 각 PC에 놓고 열려면", "PLACE")

    # 설치와 마감의 남은 시간을 이 PC에서 다시 보려면 해시를 대조한 묶음이 있어야 한다
    if not (mine / "batch.json").exists():
        append(mine / "batch.json", papers["batch.json"])
    require(read(mine / "batch.json") == papers["batch.json"], "이 확인서에 다른 묶음이 이미 있습니다")

    def place(slot):
        own = packet["nodes"].get(cfg["nodes"][slot]) if slot != CONTROL else None
        answer = call(cfg, slot, "place", batch, data=dict(first=packet["first"], approval=packet["approval"], files=own))
        require(answer["slot"] == slot and answer["state"] == "open", slot + ": 열린 것을 확인하지 못했습니다")
        return answer["until"]
    targets = [slot for slot in LINUX if slot in slots or slot == CONTROL]
    until = everyone(place, targets)
    print("OPEN", " ".join(targets), "마감 기한", time.strftime("%H:%M", time.localtime(min(until.values()))), flush=True)
    if "node5" in slots:
        prepare5(batch, papers, files[cfg["nodes"]["node5"]])
    _, answer = collect(cfg, "install", slots, batch)
    print("ROUND READY", answer["nodes"], "대. 설치 전 검사는 10분 동안만 씁니다. 지나면 같은 명령을 다시 하세요.")


def scope(action, batch):
    require(HEX.fullmatch(batch), "묶음 해시는 소문자 64자입니다")
    cfg = config()
    found = {slot: public(b64decode(text, validate=True)) for slot, text in call(cfg, CONTROL, "scopes", action, batch).items()}
    require(2 <= len(found) <= 5 and set(found) <= set(SLOTS), "답이 이상합니다")

    def place(slot):
        if slot != "node5":
            answer = call(cfg, slot, "scope", action, batch, data=dict(scope=b64encode(found[slot]).decode("ascii")))
            require(answer == dict(slot=slot, scope=digest(found[slot])), slot + ": 놓인 것을 확인하지 못했습니다")
            return
        path = TRUST / "renewal-node5" / batch / action
        relay.protected(path.parent)
        path.mkdir(exist_ok=True)
        relay.protected(path)
        if not (path / "scope.json").exists():
            append(path / "scope.json", found[slot])
        require(read(path / "scope.json") == found[slot], "node5: 다른 허가 범위가 있습니다")
    everyone(place, list(found))
    for slot, raw in found.items():
        print("SCOPE", slot, digest(raw))
    print("SCOPES PLACED", action, len(found), "대. 제어 서버의 SCOPE 줄과 같아야 합니다")
    if "node5" in found:
        print("서명 장비의 노드는 허가 파일을 같은 폴더에 놓은 뒤 pc5_manager.py renew", action, "로 들입니다")


def first5(kind, batch, files=None):
    """서명 장비의 노드. 제품이 정한 폴더와 이름만 쓴다."""
    top = TRUST / "renewal-node5" / batch
    if files is None:
        results = top / "results"
        if kind == "receipt":
            return {"receipt.json": public(read(results / "install.json"))} if (results / "install.json").exists() else {}
        if not (results / "finalize.json").exists():
            return {}
        if not (results / "attest-finalized.json").exists():
            done = subprocess.run([sys.executable, str(BASE / "tools/pc5_manager.py"), "renew", "attest-finalized", batch],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
            require(done.returncode == 0, "node5: 마감 증명을 거절했습니다")
        return {"proof.json": public(read(results / "attest-finalized.json"))}
    path = top / "finalize"
    relay.protected(top)
    path.mkdir(exist_ok=True)
    relay.protected(path)
    for name, raw in files.items():
        target = path / {"permit.json": "first-release.json", "permit.sig": "first-release.sig"}.get(name, name)
        if target.exists() and kind == "permit" and read(target) != raw:
            target.unlink()      # 5분짜리 허가를 새로 받았다
        if not target.exists():
            append(target, raw)
        require(read(target) == raw, "node5: 다른 파일이 이미 있습니다")


def first(batch):
    require(HEX.fullmatch(batch), "묶음 해시는 소문자 64자입니다")
    cfg, told = config(), {}

    def carry(kind, slot):
        """Move one file if it is there. A refusal is shown once and tried again, because every step is repeatable."""
        try:
            source = {"commit": CONTROL, "permit": "node4"}.get(kind, slot)
            if source == "node5":
                files = first5(kind, batch)
            else:
                files = {name: public(b64decode(text, validate=True)) for name, text in call(cfg, source, "first-send", kind, slot, batch)["files"].items()}
            sums = {name: digest(raw) for name, raw in files.items()}
            if not files or told.get((kind, slot)) == sums:
                return bool(files)
            target = slot if kind in ("commit", "permit") else CONTROL
            if target == "node5":
                first5(kind, batch, files)
            else:
                answer = call(cfg, target, "first-store", kind, slot, batch, data=dict(files={name: b64encode(raw).decode("ascii") for name, raw in files.items()}))
                require(answer["sha256"] == sums, target + ": 놓인 것을 확인하지 못했습니다")
            told[kind, slot] = sums
            line = f"[{slot}] {FIRST[kind]}를 놓음" if kind == "permit" else f"[{slot}] {FIRST[kind]}을 놓음"
            if kind == "permit":
                until = datetime.fromisoformat(loads(files["permit.json"])["expires"]).astimezone()
                line += f". {until:%H:%M:%S}까지 그 PC에서 마감하세요 (" + ("NB-173 finalize" if slot == "node5" else "NB-142c") + ")"
            elif kind == "receipt":
                line += f" {sums['receipt.json']}. 제어 서버에서 NB-140을 하세요"
            print(line, flush=True)
            return True
        except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
            text = str(error) if isinstance(error, ValueError) else f"{slot}: {type(error).__name__}"
            if told.get(("error", kind, slot)) != text:
                told["error", kind, slot] = text
                print("  다시 해 봅니다:", text, file=sys.stderr, flush=True)
            return False

    gone = []

    def here():
        have = call(cfg, CONTROL, "first-have", batch)
        left = have.pop("departed", None)      # 보통은 없다
        require(set(have) == {"receipt", "proof"} and all(set(slots) <= set(SLOTS) for slots in have.values())
                and (left is None or left in SLOTS and left != CONTROL), "답이 이상합니다")
        if left and not gone:
            gone.append(left)
            print(f"[{left}] 이 갱신 도중에 이탈했습니다. 이 자리의 파일은 기다리지 않습니다", flush=True)
        return have

    def rest(left):
        """Waits a little. Once a minute it asks whether one of the missing nodes has formally left."""
        rest.turn += 1
        time.sleep(PAUSE)
        if rest.turn % (60 // PAUSE) == 0:
            try:
                here()
            except (ValueError, OSError, subprocess.SubprocessError):
                pass
        return [slot for slot in left if slot not in gone]
    rest.turn = 0

    have = here()
    print("첫 갱신의 공개 파일을 나릅니다. FIRST FILES DONE이 나올 때까지 이 창을 닫지 마세요. 끊기면 같은 명령을 다시 하세요.", flush=True)
    for kind, names in have.items():
        if names:
            print("이미 놓인", FIRST[kind], " ".join(names), flush=True)
    steps = [("receipt", [s for s in SLOTS if s not in have["receipt"]]), ("commit", [s for s in SLOTS if s not in have["proof"]])]
    for kind, left in steps:
        left = [slot for slot in left if slot not in gone]
        while left:
            left = [slot for slot in left if not carry(kind, slot)]
            if left:
                left = rest(left)
    left = [slot for slot in SLOTS if slot not in have["proof"] and slot not in gone]
    while left:
        for slot in left:
            carry("permit", slot)
        left = [slot for slot in left if not carry("proof", slot)]
        if left:
            left = rest(left)
    print("FIRST FILES DONE. 제어 서버의 NB-144에 넣을 폴더: /etc/saintvision/s14-files/" + batch + "/proofs")


BOOT_PURPOSE = "saintvision/node-host-boot/v1"
BOOT_TARGET = {"tenant", "epoch", "node", "container", "previous", "layout", "host", "policy", "certificate"}
BOOT_WAIT = 1200            # 초. 이 안에 끝나지 않으면 창을 닫는다


def boot_request(cfg, slot, raw):
    """제품이 낸 원문 그대로이고, 이 자리에 정한 노드의 것이어야 한다."""
    doc = loads(raw)
    require(len(raw) <= 32768 and canonical(doc).rstrip(b"\n") + b"\n" == raw and set(doc) == BOOT_TARGET, "부팅 등록 요청이 아닙니다")
    require(all(type(doc[k]) is str and HEX.fullmatch(doc[k]) for k in ("container", "layout", "host", "policy", "certificate"))
            and (doc["previous"] is None or type(doc["previous"]) is str and HEX.fullmatch(doc["previous"])), "부팅 등록 요청이 아닙니다")
    require(doc["node"] == cfg["nodes"][slot], "다른 노드의 요청입니다")
    # 조직과 세대는 노드의 말이 아니라, 이 PC의 키로 seal 때 서명해 둔 범위와 대조한다.
    require(type(doc["tenant"]) is str and str(UUID(doc["tenant"])) == doc["tenant"] and type(doc["epoch"]) is str, "부팅 등록 요청이 아닙니다")
    home = TRUST / "issuance/regular" / doc["tenant"]
    require(os.path.lexists(home / "ca.pem"), "이 PC가 닫은 조직의 요청이 아닙니다")
    body = dict(scope=dict(tenant=doc["tenant"], epoch=doc["epoch"], nodes=cfg["nodes"]), ca=digest(public(read(home / "ca.pem"))))
    saved = home / ("scope-" + digest(canonical(body)) + ".sig")
    require(os.path.lexists(saved), "이 PC가 닫은 조직과 세대의 요청이 아닙니다")
    verify(TRUST, "bootstrap", read(saved).decode("ascii"), SEAL + canonical(body))
    return doc


def boot_grant(target, raw):
    doc = loads(raw)
    require(len(raw) <= 32768 and canonical(doc).rstrip(b"\n") + b"\n" == raw and set(doc) == {"purpose", "target", "observed", "expires"}
            and doc["purpose"] == BOOT_PURPOSE, "부팅 등록 확인이 아닙니다")
    require(doc["target"] == target, "이 요청의 확인이 아닙니다")
    observed, expires = (datetime.fromisoformat(doc[k]) for k in ("observed", "expires"))
    now = datetime.now(timezone.utc)
    require(observed.utcoffset() == expires.utcoffset() == timedelta(0) and timedelta(0) < expires - observed <= timedelta(seconds=315)
            and observed <= now + timedelta(seconds=5), "확인의 시각이 이상합니다. 시계를 확인하세요")
    require(now < expires, "5분이 지났습니다. 그 PC의 NB-10a부터 다시 하세요")
    return expires


def boot(slot):
    cfg, end = config(), time.monotonic() + BOOT_WAIT

    def wait(ask):
        """거절은 한 번만 보이고 다시 묻는다. 모든 단계는 되풀이해도 같다."""
        told = None
        while time.monotonic() < end:
            try:
                found = ask()
                if found is not None:
                    return found
            except (OSError, subprocess.SubprocessError) as error:
                if told != type(error).__name__:
                    told = type(error).__name__
                    print("  다시 해 봅니다:", told, file=sys.stderr, flush=True)
            time.sleep(1)
        raise ValueError("20분 안에 끝나지 않았습니다. 같은 명령을 다시 하세요")

    def fetch(source, kind):
        files = call(cfg, source, "boot-send", kind, slot)["files"]
        require(type(files) is dict and set(files) <= {"file"}, "답이 이상합니다")
        return public(b64decode(files["file"], validate=True)) if files else None

    def hand(target, kind, raw, **more):
        data = more or dict(file=b64encode(raw).decode("ascii"))
        require(call(cfg, target, "boot-store", kind, slot, data=data) == dict(sha256=digest(raw)), target + ": 놓인 것을 확인하지 못했습니다")

    print(f"{slot}의 부팅 등록 파일을 나릅니다. BOOT FILES DONE이 나올 때까지 이 창을 닫지 마세요.", flush=True)
    raw = wait(lambda: fetch(slot, "request"))
    target, asked = boot_request(cfg, slot, raw), digest(raw)
    if slot != CONTROL:
        hand(CONTROL, "request", raw)
    print(f"[{slot}] 요청을 놓음 {asked}. 제어 서버에서 NB-10b를 하세요", flush=True)

    def granted():
        found = fetch(CONTROL, "grant")
        return found if found is not None and loads(found).get("target") == target else None
    raw = wait(granted)
    began = time.monotonic()
    until, name = boot_grant(target, raw), digest(raw)
    if slot != CONTROL:
        hand(slot, "grant", raw)
    home = private(private(TRUST / "handover") / ("boot-" + name))
    if not (home / "grant.json").exists():
        append(home / "grant.json", raw)
    require(read(home / "grant.json") == raw, "이 PC에 다른 확인이 있습니다")
    print(f"[{slot}] 확인을 놓음 {name}. {time.monotonic() - began:.1f}초. {until.astimezone():%H:%M:%S}까지 NB-235a의 서명과 NB-10c를 끝내세요", flush=True)
    print("서명할 폴더", home, flush=True)

    def signed():
        boot_grant(target, raw)     # 기한
        if not (home / "grant.sig").exists():
            return None
        try:
            found = read(home / "grant.sig")
        except ValueError:          # 아직 쓰는 중
            return None
        return found if len(found) == 64 else None
    signature = wait(signed)
    began = time.monotonic()
    hand(slot, "signature", signature, grant=name, signature=b64encode(signature).decode("ascii"))
    boot_grant(target, raw)         # 놓는 동안 기한이 지났으면 끝났다고 하지 않는다
    left = int((until - datetime.now(timezone.utc)).total_seconds())
    print(f"[{slot}] 서명을 놓음. {time.monotonic() - began:.1f}초. 남은 시간 {left}초. 그 PC에서 바로 NB-10c를 하세요")
    print("BOOT FILES DONE", slot, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("gather")
    commands.add_parser("carry")
    commands.add_parser("seal")
    commands.add_parser("observe").add_argument("--without", action="append", choices=SLOTS, default=[])
    commands.add_parser("round").add_argument("batch")
    commands.add_parser("boot").add_argument("slot", choices=LINUX)
    commands.add_parser("first").add_argument("batch")
    part = commands.add_parser("scope")
    part.add_argument("step", choices=("install", "finalize"))
    part.add_argument("batch")
    args = parser.parse_args()
    require(sys.stdin.isatty(), "사용자가 직접 연 창에서만 합니다")
    if args.action == "round":
        renewal(args.batch)
    elif args.action == "boot":
        boot(args.slot)
    elif args.action == "first":
        first(args.batch)
    elif args.action == "scope":
        scope(args.step, args.batch)
    elif args.action == "observe":
        observe(args.without)
    else:
        {"gather": gather, "carry": carry, "seal": seal}[args.action]()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        sys.exit("중단: " + (str(error) if type(error) is ValueError else type(error).__name__))
