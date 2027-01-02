"""A pytest plugin for the five-node rehearsal: its renewal papers are made by the field blocks NB-272, NB-273b and NB-275, with certificates
of six days. The machine starts four and a half days in the past; before the second renewal the clock goes forward to the present, as if the
days had passed with everything running. Installing, switching and closing stay with the rehearsal's own code."""
import contextlib
from datetime import datetime, timedelta, timezone
import getpass
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import psycopg

HERE = Path(__file__).resolve().parent
AHEAD = 388800
BUNDLES, PUBLIC, EVIDENCE = (Path("/etc/saintvision") / n for n in ("renewal-bundles", "founding-public", "founding-evidence"))
ISSUER = Path("/var/lib/saintvision-issuance/issuer/encrypted.key")
LABELS = ("new, place, import 가운데 하나", "첫 갱신이면 first, 둘째부터 later", "NB-174의 observe가 낸 관측 폴더. place이면 -",
          "NB-174의 observe가 낸 nonce 64자. place이면 -", "import이면 RENEWAL_REQUEST 줄의 작업 번호. 아니면 -")


def split(linux, cycle, csrs, number, secret):
    sys.path.insert(0, str(HERE))
    from terminal import Terminal, block, note
    import founding_prepare as made
    import node_offline_renewal as renewal
    from cryptography.hazmat.primitives import serialization as ser
    from node_renewal_exchange import capture  # noqa: F401  the product's own module the blocks go through
    from node_transition_approval import TRUST, digest
    import second_live

    r, turn = linux.r, ("first", "later")[number - 1]
    exchange, regular, phrase = TRUST / "issuance/exchange", TRUST / "issuance/regular" / r.tenant, secret.decode()
    key = r.tmp / "owner-renew.key"

    def say(*words):
        note(*words)
        print(*words, flush=True)
    if number == 1:
        # What earlier steps of the site leave: NB-174 gather and the evidence step, NB-246, NB-270b, NB-271a, the issuing key on PC2.
        shutil.copytree(linux.public, PUBLIC)
        for path in (PUBLIC, *PUBLIC.rglob("*")):
            path.chmod(0o700 if path.is_dir() else 0o600)
        r.put(EVIDENCE / "confirmed.json", renewal.canonical({slot: made.bundle(PUBLIC, slot) for slot in sorted(made.SLOTS)}))
        r.put(Path("/etc/saintvision/revocations.json"), b"[]")
        for path in (exchange, regular):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        r.put(regular / "ca.pem", (cycle.state / "ca.pem").read_bytes())
        r.put(ISSUER, (r.tmp / "ca.key").read_bytes())
        r.put(key, r.bootstrap.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(secret)))
        from cryptography import x509
        ends = [c.not_valid_after_utc for c in x509.load_pem_x509_certificates((cycle.state / "ca.pem").read_bytes())]
        assert len(GRANTED) == 1 and GRANTED[0] <= min(ends), (GRANTED, ends)
        say("NODE_GRANT_DAYS 30")
        layout = TRUST / "layout-state"
        if not layout.exists():
            r.put(layout, str(cycle.state).encode())
        assert layout.read_text() == str(cycle.state), "another founding folder"
    requests = lambda: sorted(p.name for p in cycle.state.glob("renewal-*.request"))
    folders = lambda: sorted(p.name for p in exchange.iterdir())

    def floors():
        from copy import copy
        sample = copy(cycle)
        sample.output = cycle.output / secrets.token_hex(8)
        return sample.floors()

    cycle.output.mkdir(parents=True, mode=0o700, exist_ok=True)
    with Terminal(hide=(phrase,)) as t:
        def paste(name, values, **kw):
            code, out, _ = t.paste(block(name, values), limit=240, **kw)
            return code, out

        def ok(name, values, wanted, **kw):
            code, out = paste(name, values, **kw)
            if code or wanted not in out:
                say("FAIL", name, number, code, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-700:])
                raise AssertionError(name)
            say("OK", name, number)
            return out

        def no(label, name, values, wanted, **kw):
            before = requests(), folders(), sorted(p.name for p in BUNDLES.iterdir()) if BUNDLES.exists() else []
            code, out = paste(name, values, **kw)
            after = requests(), folders(), sorted(p.name for p in BUNDLES.iterdir()) if BUNDLES.exists() else []
            if not code or wanted not in out or before != after:
                say("FAIL", name, label, code, before == after, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-700:])
                raise AssertionError((name, label))
            say("REFUSED", name, label, code)
        t.helper("NB-T0")
        t.helper("NB-T1", {"후보 저장소 폴더": Path.cwd(), "최종 승인 SHA 40자": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(), "비공개 작업 폴더": r.tmp})
        t.helper("NB-T2", {"대조한 정기갱신 패키지 폴더": cycle.pilot.parents[1], "state 폴더": cycle.state, "이번 묶음 폴더": cycle.state})
        ask = lambda step, job="-", seen=None, turn=turn: dict(zip(LABELS, (step, turn, *(("-", "-") if step == "place" else map(str, seen or floors())), job)))
        if number == 1:
            no("nothing made yet", "NB-272", ask("place"), "new를 시작한 기록이 없습니다")
            no("a step with a value left out", "NB-272", ask("import", seen=("/root", "0" * 64)), "STEP과 그 단계의 세 값")
            for label, harm in (("a changed certificate request", lambda raw: raw.replace(b"\n-----END", b"\n\n-----END", 1)), ("a missing certificate request", None)):
                one = PUBLIC / "node4.csr"
                kept = one.read_bytes()
                one.write_bytes(harm(kept)) if harm else one.unlink()
                no(label, "NB-272", ask("new"), "중단: ")
                one.write_bytes(kept)
                one.chmod(0o600)
            no("a new that made nothing", "NB-272", ask("place"), "그 뒤에 만들어진 요청이 없습니다")
            state = TRUST / "layout-state"
            kept = state.read_bytes()
            state.write_bytes(kept + b"x")
            no("another founding folder", "NB-272", ask("new"), "STATE가 이 PC에 적힌")
            state.write_bytes(kept)
        else:
            no("six days left, far too early", "NB-272", ask("new"), "제품이 거절했습니다")
            # The request of the first renewal is still here. It must not be shown as the one of this attempt.
            no("only the request of the last renewal", "NB-272", ask("place"), "그 뒤에 만들어진 요청이 없습니다")
            was = time.time()
            time.clock_settime(time.CLOCK_REALTIME, was + AHEAD)
            say("CLOCK_FORWARD", AHEAD)
            # The rehearsal has no login server: its keys were given five days when it began, and NB-154 wants 72 hours of them.
            # On the site NB-154 asks the login server itself. Here the same keys are given five days again; fetching is tried in login_keys.py.
            held = linux.svc.home / "jwks.json"
            keys = json.loads(held.read_bytes())
            assert keys["expiresAt"] - time.time() < 72 * 3600
            r.put(held, renewal.canonical({**keys, "expiresAt": int(time.time()) + 5 * 86400}))
            say("STAND_IN login keys given five days again")
            linux.svc.online(2)  # every node seen again, after the days that passed
        have = set(requests())
        out = ok("NB-272", ask("new"), "RENEWAL_REQUEST ")
        (made_now,) = set(requests()) - have
        op = re.search(r"RENEWAL_REQUEST (\S+)", out)[1]
        assert made_now == f"renewal-{op}.request" and out.count("CSR_OK node") == 5
        raw = (cycle.state / made_now).read_bytes()
        body = renewal.parse(raw)["request"]
        current = re.search(r"currentSHA256 ([0-9a-f]{64})", out)[1]
        assert re.search(r"requestHash +([0-9a-f]{64})", out)[1] == digest(raw) and current == renewal.inventory(body)
        assert (body["leafSeconds"], body["overlapSeconds"], body["safetyHours"]) == (518400, (14400, 21600)[number - 1], 48)
        say("SIX_DAY_REQUEST", number, body["leafSeconds"], body["overlapSeconds"])
        # The power goes before the request reaches the exchange folder.
        shutil.rmtree(exchange / op)
        no("the earlier request never placed", "NB-272", ask("new"), "STEP=place를 먼저")
        fake = "00000000-0000-4000-8000-00000000000a"
        r.put(cycle.state / f"renewal-{fake}.request", renewal.canonical(dict(request=dict(body, operation=fake), source="")))
        no("two requests since the start", "NB-272", ask("place"), "둘 이상입니다")
        (cycle.state / f"renewal-{fake}.request").unlink()
        assert f"RENEWAL_REQUEST {op} " in ok("NB-272", ask("place"), "다시 놓은 요청 1")
        assert (exchange / op / "request.json").read_bytes() == raw
        # The site's recovery note makes the same folder itself; its copy must be the same bytes.
        shutil.rmtree(exchange / op)
        second_live.note(linux, raw, (cycle.state / "ca.pem").read_bytes(), number)
        assert (exchange / op / "request.json").read_bytes() == raw
        no("no answer yet", "NB-272", ask("import", op), "중단: ")
        ok("NB-273b", {"PC3 화면에서 적은 작업 번호": op, "PC3 화면에서 적은 currentSHA256 64자": current}, f"CURRENT_READY node2 {op} {current}")
        r.mark("confirmation wait start")
        with contextlib.redirect_stdout(io.StringIO()), patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch.object(getpass, "getpass", return_value=phrase), patch("builtins.input", return_value=digest(raw)):
            proof = renewal.confirm(TRUST, raw, key)  # NB-274 on PC5 runs this command; its own test is on Windows
        r.put(exchange / op / "approval.json", proof)
        ok("NB-275", {"PC3 화면에서 적은 작업 번호": op}, "RENEWAL_SIGNED " + op, say=[("Key passphrase: ", phrase + "\r")])
        answer = (exchange / op / "response.json").read_bytes()
        no("the overlap of the other renewal", "NB-272", ask("import", op, turn=("later", "first")[number - 1]), "TURN을 확인합니다")
        no("a number of no request", "NB-272", ask("import", "00000000-0000-4000-8000-000000000000"), "이 PC가 만든 요청이 아닙니다")
        for attempt in range(2):  # the same words again after a stop
            out = ok("NB-272", ask("import", op), f"RENEWAL_IMPORTED {op} 노드 5")
            batch = re.search(r"묶음 해시 ([0-9a-f]{64})", out)[1]
            assert digest((BUNDLES / op / "batch.json").read_bytes()) == batch and f"BUNDLE={BUNDLES / op}" in out
    for name, data in (("request", raw), ("approval", proof), ("response", answer)):
        r.put(cycle.output / (name + ".json"), data)
    wanted = cycle.bundle
    cycle.bundle = BUNDLES / op
    PLACED.append(cycle.bundle)
    if number == 2:  # loaded here, as late as the rehearsal itself does
        import handover_second
        real_previous(handover_second)
        with_reason(handover_second, cycle, linux)
    if number == 1:  # the rehearsal finds the previous bundle under its own name
        wanted.mkdir(mode=0o700)
        subprocess.run(["mount", "--bind", cycle.bundle, wanted], check=True)
    manifest = json.loads((cycle.bundle / "batch.json").read_bytes())
    assert (renewal.utc(manifest["overlapExpiresAt"]) - renewal.utc(manifest["createdAt"])).total_seconds() == (14400, 21600)[number - 1]
    with psycopg.connect(json.loads((cycle.state / "private-state.json").read_bytes())["adminDSN"]) as db:
        db.execute("SELECT 1")
    say("SIX_DAY_IMPORTED", number)


GRANTED, PLACED = [], []


def real_previous(module):
    """NB-182 wants the folder the product wrote down for the last renewal. The rehearsal types its own name of it, a second mount of the same
    folder, which the product refuses. Type the real one; on a refusal also show the product's own code."""
    import inspect
    text = inspect.getsource(module.field_scope)
    for old, new in (('PREVIOUS=r.tmp/"five-renew"', "PREVIOUS=PLACED[0]"),
                     ('re.findall(r"중단: ([가-힣 ]+)", proc.before)', r're.findall(r"중단: ([가-힣 ]+)|refused\W+([A-Z_]+)", proc.before)')):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    module.PLACED = PLACED
    exec(compile(text, module.__file__, "exec"), module.__dict__)


@contextlib.contextmanager
def busy(state, node):
    """Keep the one place where a node answers a health question: a question whose body never comes, asked again as soon as the node gives up."""
    import http.client
    import threading
    import lan_pilot as pilot
    from inv.node_transport import NodeTLSClient, endpoint_parts
    client, doc = NodeTLSClient(**pilot.tls(state)), pilot.load(state)
    with psycopg.connect(doc["adminDSN"]) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,false)", (doc["tenantId"],))
        endpoint = db.execute("SELECT endpoint FROM inv.node_channels WHERE node_id=%s", (node,)).fetchone()[0]
    host, port = endpoint_parts(endpoint)
    done, held, seen = threading.Event(), threading.Event(), []

    def hold():
        while not done.is_set():
            conn = http.client.HTTPSConnection(host, port, context=client.context, timeout=8)
            try:
                conn.putrequest("POST", "/v1/heartbeats")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", "80")
                conn.endheaders()
                conn.sock.settimeout(0.3)
                try:
                    seen.append(conn.sock.recv(12))  # an answer at once: somebody else was first
                except TimeoutError:
                    held.set()
                    conn.sock.settimeout(8)
                    conn.sock.recv(12)
            except OSError as problem:
                seen.append(type(problem).__name__)
            finally:
                conn.close()
    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    try:
        assert held.wait(20), seen[-5:]
        yield
    finally:
        done.set()
        thread.join(20)


def with_reason(module, cycle, linux):
    """The owner's round. When it is refused, NB-377 on PC3 says why; once it is ready, the same is done on purpose with a busy node."""
    ask, tried = module.round_command, []

    def say(*words):
        from terminal import note
        note(*words)
        print(*words, flush=True)

    def reason(batch):
        from terminal import Terminal, block
        with Terminal() as t:
            t.helper("NB-T0")
            t.helper("NB-T1", {"후보 저장소 폴더": Path.cwd(), "최종 승인 SHA 40자": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(), "비공개 작업 폴더": linux.r.tmp})
            t.helper("NB-T2", {"대조한 정기갱신 패키지 폴더": "/opt/saintvision/normal", "state 폴더": cycle.state, "이번 묶음 폴더": cycle.bundle})
            code, out, _ = t.paste(block("NB-377", {"round에 적은 묶음 해시 64자": batch}), limit=150)
        say("NB-377 SAID", code, re.sub(r"[0-9a-f]{32,}", "<hex>", " / ".join(out.split("FLEET_REASON", 1)[-1].split("\n")))[:300])
        return code, out

    def round_command(*args):
        try:
            answer = ask(*args)
        except RuntimeError as problem:
            if args[0] == "round" and "the fleet check refused" in str(problem):
                say("ROUND_REFUSED_BY_ITSELF")  # not arranged here: it stays a failure
                reason(args[1])
            raise
        if args[0] != "round" or tried:
            return answer
        tried.append(1)
        code, out = reason(args[1])
        assert code == 0 and "지금 한 재검사는 통과했습니다" in out
        import time
        time.sleep(61)  # the next observation must be a minute away from this one
        with busy(cycle.state, linux.ids["node2"]):
            try:
                ask(*args)
            except RuntimeError as problem:
                assert "refused: round: the fleet check refused" in str(problem), problem
            else:
                raise AssertionError("a busy node was not noticed")
            say("ROUND_REFUSED_WHILE_BUSY")
            code, out = reason(args[1])
            assert code == 0 and "다른 확인을 받고 있습니다" in out
        again = ask(*args)
        assert "ROUND READY 5" in again
        say("ROUND_READY_AGAIN 5")
        return again
    module.round_command = round_command


def longer(run):
    """NB-152 ends the permission of the nodes after a year or with the issuing CA. The rehearsal ends it with the plan, after four hours,
    which no node outlives by days. Here it ends after thirty days; split() checks that the CA lasts at least as long."""
    def start(doc, nodes, commands, image, expires, **kw):
        end = datetime.now(timezone.utc) + timedelta(days=30)
        GRANTED.append(end)
        return run(doc, nodes, commands, image, end.strftime("%Y-%m-%dT%H:%M:%SZ"), **kw)
    return start


def pytest_configure(config):
    from field_c19 import fleet_why
    fleet_why.install()
    import first_founding_real
    import node_layout_fleet
    first_founding_real.split = split
    node_layout_fleet.run = longer(node_layout_fleet.run)
