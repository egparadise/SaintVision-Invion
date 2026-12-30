"""One continuous Docker event stream for the disposable fleet. Never reconnect."""

from collections import Counter
from contextlib import contextmanager
import http.client
import json
import os
import re
import secrets
import socket
from threading import Event, Thread


PUBLIC = re.compile(
    r"cpu-events (?:receipt cid=[01] exit=-?[0-9]{1,3} stdout=[01]:[0-9]{1,8}:[0-9a-f]{64} "
    r"stderr=[01]:[0-9]{1,8}:[0-9a-f]{64}|unmeasured|markers-ok|history=(?:suffix|complete|different) live=[0-9]{1,6} retained=[0-9]{1,6}"
    r"|(?:create|start|die) live=[0-9]{1,6} history=[0-9]{1,6} foreign=[0-9]{1,6} missing=[01] duplicate=[01])"
)


def report(message):
    line = "cpu-events " + message
    if not PUBLIC.fullmatch(line):
        raise ValueError("invalid event diagnostic")
    if path := os.getenv("TRANSITION_ADMISSION_LOG"):
        with open(path, "a", encoding="ascii") as out:
            print(line, file=out)


class Engine(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect("/var/run/docker.sock")


def compact(event):
    actor = event["Actor"]
    return (event["Type"], event["Action"], actor["ID"], event["timeNano"],
            (actor.get("Attributes") or {}).get("ai.saintvision.command"))


def compare(live, history, ledger):
    # Compare the same closed interval, including unrelated events that consume
    # the daemon's history. Only an exact retained suffix proves truncation.
    history = [e for e in history if live[0][3] <= e[3] <= live[-1][3]]
    suffix = bool(history) and history == live[-len(history):]
    status = "complete" if history == live else "suffix" if suffix else "different"
    report(f"history={status} live={len(live)} retained={len(history)}")
    job, cid, node = ledger["job"], ledger["cid"], ledger["node"]
    actions = ("create", "start", "die")

    def jobs(rows):
        return [e for e in rows if e[0] == "container" and e[1] in actions
                and (e[4] == job or e[2] == cid)]

    selected, prior = jobs(live), jobs(history)
    bad = False
    for action in actions:
        hits = [e for e in selected if e[1] == action]
        previous = sum(e[1] == action for e in prior)
        foreign = sum(e[2] != cid or e[4] != job for e in hits)
        report(f"{action} live={len(hits)} history={previous} foreign={foreign} "
               f"missing={int(not hits)} duplicate={int(len(hits)>1)}")
        bad |= len(hits) != 1 or bool(foreign)
    if bad or [e[1] for e in selected] != list(actions):
        raise ValueError("CPU lifecycle differs")
    if Counter(prior) - Counter(selected) or not suffix:
        report("unmeasured")
        raise ValueError("unmeasured Docker event coverage")
    return [dict(Action=a, Actor={"ID": i}, timeNano=t)
            for typ, a, i, t, _ in live if typ == "container" and i in (node, cid)
            and a in ("create", "start", "kill", "die", "stop")]


@contextmanager
def capture(docker, directory):
    marker = "sv-five-events-" + secrets.token_hex(16)
    opened, closed = Event(), Event()
    live = []
    engine = Engine("localhost")
    created = False
    try:
        # Docker flushes response headers once subscribed. No since/replay.
        engine.request("GET", "/events")
        response = engine.getresponse()
        if response.status != 200:
            raise ValueError("event subscription unavailable")
        if engine.sock is not None:
            engine.sock.settimeout(None)

        def read():
            try:
                for line in response:
                    event = compact(json.loads(line))
                    if event[:3] == ("volume", "create", marker):
                        opened.set()
                    if opened.is_set():
                        live.append(event)
                    if len(live) > 100000:
                        return
                    if event[:3] == ("volume", "destroy", marker):
                        closed.set()
                        return
            except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
                return  # A missing end marker always fails.

        reader = Thread(target=read, daemon=True)
        reader.start()
        docker("volume", "create", marker)
        created = True
        if not opened.wait(5):
            raise ValueError("late event subscription")
        yield
        docker("volume", "rm", marker)
        created = False
        if not closed.wait(5):
            raise ValueError("incomplete event stream")
        report("markers-ok")
        def stamp(ns):
            return f"{ns // 10**9}.{ns % 10**9:09d}"
        raw = docker("events", "--since", stamp(live[0][3]-1), "--until", stamp(live[-1][3]+1),
                     "--format", "{{json .}}")
        history = [compact(json.loads(line)) for line in raw.splitlines()]
        result = compare(live, history, json.loads((directory/"running.json").read_bytes()))
        with (directory/"live-events.json").open("x") as out:
            json.dump(result, out)
    finally:
        if not closed.is_set():
            report("unmeasured")
        if created:
            docker("volume", "rm", marker, check=False)
        engine.close()

def check_continuity(outcome, cid):
    import base64
    import hashlib
    from inv.output_ingestion import output_bytes

    receipt = outcome["receipt"]
    code = receipt["exitCode"]
    if type(code) is not int or not -1 <= code <= 255:
        raise ValueError("invalid CPU exit code")
    artifact = json.loads(output_bytes(receipt)) if "output" in receipt else {}
    matched = receipt["containerId"] == cid
    fields = [f"receipt cid={int(matched)} exit={code}"]
    # The probe calls fmt.Println once and exits normally.
    for key, expected in (("stdout", b"renewal-continuity-complete"+bytes([10])), ("stderr", b"")):
        data = base64.b64decode(artifact.get(key, ""), validate=True)
        fields.append(f"{key}={int(data==expected)}:{len(data)}:{hashlib.sha256(data).hexdigest()}")
        matched &= data == expected
    report(" ".join(fields))
    if not matched or code != 0:
        raise ValueError("CPU result lost, interrupted or changed during ordinary rotation")
