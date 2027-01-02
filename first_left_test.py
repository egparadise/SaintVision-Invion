"""sv_round.py first: a member leaves while its files are awaited. No network; the answers of the hosts are played."""
import contextlib, io, json, sys
from base64 import b64encode
sys.path.insert(0, sys.argv[1])
import sv_round as r


def play(gone_after, keeps=("receipt", "proof")):
    """node2 never delivers what is not in keeps. From turn gone_after on the controller reports its departure."""
    have, turns, said = {"receipt": [], "proof": []}, [0], io.StringIO()

    def call(cfg, slot, *words, data=None, timeout=0):
        if words[0] == "first-have":
            left = {"departed": "node2"} if gone_after is not None and turns[0] >= gone_after else {}
            return {**{k: list(v) for k, v in have.items()}, **left}
        kind, who = words[1], words[2]
        if words[0] == "first-send":
            there = who != "node2" or (kind in keeps if kind in ("receipt", "proof") else "proof" in keeps)
            doc = {"permit.json": dict(expires="2999-01-01T00:00:00+00:00"), "permit.sig": {}} if kind == "permit" else {kind + ".json": dict(x=1)}
            return dict(files={k: b64encode(json.dumps(v).encode()).decode() for k, v in doc.items()} if there else {})
        if kind in have and who not in have[kind]:
            have[kind].append(who)
        return dict(sha256={k: r.digest(__import__("base64").b64decode(v)) for k, v in data["files"].items()})

    def sleep(_):
        turns[0] += 1
        if turns[0] > 200:
            raise TimeoutError
    r.call, r.config, r.time.sleep = call, lambda **_: {}, sleep
    r.first5 = lambda kind, batch, files=None: {kind + ".json": b"{}"}
    with contextlib.redirect_stdout(said):
        try:
            r.first("a" * 64)
        except TimeoutError:
            return said.getvalue(), have, False
    return said.getvalue(), have, True


text, have, ended = play(None)
assert ended and "이탈" not in text and sorted(have["proof"]) == list(r.SLOTS) and "\nFIRST FILES DONE" in text, text
text, have, ended = play(None, keeps=())
assert not ended and "\nFIRST FILES DONE" not in text and "node2" not in have["receipt"], text      # still waited for
for when in (0, 1, 30):
    for keeps in ((), ("receipt",)):
        text, have, ended = play(when, keeps)
        assert ended and text.count("[node2] 이 갱신 도중에 이탈했습니다") == 1 and "\nFIRST FILES DONE" in text, (when, keeps, text)
        assert sorted(have["proof"]) == ["node1", "node3", "node4", "node5"], have
print("FIRST LEFT PASS")
