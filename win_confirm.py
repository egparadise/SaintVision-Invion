# ---- the second check of a renewal: how the hash arrives, and what is left behind when it does not
# The line is the handbook's. Every window has its own request, and runs at the same time.
HASH, WAITING, WORD = r"Retype request SHA256: ?", r"Wait 60 seconds before confirming\.", "trial passphrase"
pieces = lambda w, text, n: [(w.send(text[i:i + n], enter=False), time.sleep(0.025)) for i in range(0, len(text), n)]


def after(w, act):
    w.wait(HASH + "|Renewal stopped", 100) and re.search(HASH, w.text()[w.at:]) and (time.sleep(0.35), act())


def early(w, act):
    w.wait(WAITING, 40); time.sleep(20); act()


HANGUL = str.maketrans("abcdef", "ㅁㅠㅊㅇㄷㄹ")
WIDE = {ord(c): ord(c) + 0xFEE0 for c in "0123456789abcdef"}
GOOD = {
    "한 번에": lambda w, h: after(w, lambda: w.send(h)),
    "16자씩": lambda w, h: after(w, lambda: (pieces(w, h, 16), w.send(""))),
    "한 글자씩": lambda w, h: after(w, lambda: (pieces(w, h, 1), w.send(""))),
    "붙여넣기 끝이 CRLF": lambda w, h: after(w, lambda: w.send(h + "\r\n", enter=False)),
    "기다리는 동안 먼저 입력": lambda w, h: early(w, lambda: w.send(h)),
}
BAD = {
    "기다리는 동안 Enter만": lambda w, h: early(w, lambda: w.send("")),
    "앞뒤에 빈칸": lambda w, h: after(w, lambda: w.send(" " + h + " ")),
    "대문자": lambda w, h: after(w, lambda: w.send(h.upper())),
    "한글 입력 상태": lambda w, h: after(w, lambda: w.send(h.translate(HANGUL))),
    "전각 숫자": lambda w, h: after(w, lambda: w.send(h.translate(WIDE))),
    "한 글자 빠짐": lambda w, h: after(w, lambda: w.send(h[:-1])),
    "암호가 틀림": lambda w, h: after(w, lambda: w.send(h)),
    "Ctrl+C": lambda w, h: early(w, lambda: w.send("\x03", enter=False)),
    "창을 닫음": lambda w, h: early(w, w.close),
    "시계가 60초에 못 미침": lambda w, h: None,
}
plan = [(name, GOOD[name], True) for name in GOOD for _ in range(6 if name == "한 번에" else 2)] + [(name, BAD[name], False) for name in BAD]
CROSS = part == "cross"      # the approved tool and the fixed one, side by side, past the same clock mark
if CROSS:
    plan = [("고친 도구" if i % 2 else "지금 도구", GOOD["한 번에"], True) for i in range(24)]
env = dict(os.environ, PYTHONPATH=r"product\tools;product\deploy\lan;product\services\control-plane\src;product\services\control-plane")
subprocess.run([sys.executable, "-B", "win_confirm_fixture.py", str(T / "out/c"), *[f"w{i}" for i in range(len(plan))]], env=env, check=True)
w = Window()
w.line(f"Copy-Item -Recurse C:\\trial\\copy '{COPY}'; Copy-Item -Recurse C:\\trial\\out\\c c; Copy-Item C:\\trial\\short.py .")
lock, opening = threading.Lock(), threading.Lock()


def window(i):
    with opening:      # one login at a time
        v = Window()
    v.line(f"$env:USERPROFILE = '{HOME}\\c\\w{i}'; $Work = \"$env:USERPROFILE\\SaintVisionIssuance\\issuance\\exchange\\work\"; $Py = '{PY}'; Set-Location '{COPY}'")
    return v


def run(v, how, h, word, short=False, fixed=False):
    tool = f"{HOME}\\short.py" if short else "tools/node_offline_renewal_fixed.py" if fixed else "tools/node_offline_renewal.py"
    v.at = len(v.text()); start = v.at
    v.send(f"& $Py -B {tool} confirm --request \"$Work\\request.json\" --owner-key \"$env:USERPROFILE\\SaintVisionIssuance\\bootstrap\\encrypted.key\" --output \"$Work\\approval.json\"; \"CODE=$LASTEXITCODE\"")
    began = time.monotonic()
    seen = {}
    def watch():
        while time.monotonic() - began < 110 and "stopped" not in seen and v.p.isalive():
            now = v.text()[start:]
            for key, pattern in (("waiting", WAITING), ("hash", HASH), ("stopped", r"Renewal stopped|Renewal confirm complete")):
                if key not in seen and re.search(pattern, now):
                    seen[key] = round(time.monotonic() - began, 2)
                    seen["up"] = round(time.monotonic())
            time.sleep(0.02)
    threading.Thread(target=watch, daemon=True).start()
    how(v, h)
    asked = False
    while time.monotonic() - began < 110:
        now = v.text()[start:]
        if not asked and re.search(r"Key passphrase: ?", now):
            asked = True; time.sleep(0.35); v.send(word)
        if re.search(r"CODE=-?\d", now) or not v.p.isalive():
            break
        time.sleep(0.1)
    now = v.text()[start:]
    return dict(text=now, prompt=bool(re.search(HASH, now)), asked=asked, done="Renewal confirm complete" in now, seconds=seen)


def left(i):
    """What the tool wrote. The confirmation is spent only when it is complete."""
    home = Path(rf"{HOME}\c\w{i}\SaintVisionIssuance\issuance")
    return sorted(p.name.split("-")[0] for p in home.glob("regular/*/*")) + sorted(p.name for p in (home / "exchange/work").iterdir())


CLEAN_LEFT, DONE_LEFT = ["ca.pem", "current.sha256", "request.json"], ["ca.pem", "confirm", "confirm", "current.sha256", "approval.json", "request.json"]
missed = []


def trial(i):
    name, how, good = plan[i]
    h = sha(T / f"out/c/w{i}/SaintVisionIssuance/issuance/exchange/work/request.json")
    v = window(i)
    if CROSS:
        ready.wait()
        time.sleep(i * 0.37)
    a = run(v, how, h, "wrong phrase" if name == "암호가 틀림" else WORD, short="시계" in name, fixed=name == "고친 도구")
    state = left(i)
    with lock:
        print("TRY", name, {k: a[k] for k in ("prompt", "asked", "done", "seconds")}, state, flush=True)
        if "시계" not in name and not a["prompt"] and "ValueError" in a["text"]:
            missed.append(name); print("REPRODUCED before the prompt", name, a["seconds"], flush=True)
        elif good:
            check("확인됨: " + name, a["done"] or name.endswith("CRLF"), a["text"])
        else:
            check("멈춤: " + name, not a["done"], a["text"])
        if not a["done"]:
            check("멈춘 뒤 아무 기록도 쓰지 않음: " + name, state == CLEAN_LEFT, state)
    if a["done"]:
        v.close(); return
    if name == "창을 닫음":
        v = window(i)
    for _ in range(3):      # the same request again, in the same window
        b = run(v, GOOD["한 번에"], h, WORD)
        if b["done"] or b["prompt"]:
            break
        with lock:
            missed.append("다시: " + name); print("REPRODUCED before the prompt, again:", name, b["seconds"], flush=True)
    with lock:
        check("같은 요청으로 다시 하면 확인됨: " + name, b["done"] and left(i) == DONE_LEFT, (b["text"], left(i)))
    v.close()


ready = threading.Barrier(len(plan), action=lambda: passing()) if CROSS else None


def passing():
    """Start about 35 s before the computer has been on for a power of two of seconds."""
    now = time.monotonic()
    mark = next(2 ** n for n in range(9, 20) if 2 ** n - 35 > now)
    print("CROSS mark", mark, "now", round(now), flush=True)
    time.sleep(mark - 35 - now)


jobs = [threading.Thread(target=trial, args=(i,)) for i in range(len(plan))]
for j in jobs:
    j.start()
for j in jobs:
    j.join()
print("CONFIRM windows", len(plan), "stopped before the prompt", len(missed), missed, flush=True)
w.close()
