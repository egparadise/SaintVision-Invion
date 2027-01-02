"""Paste a block into a real, open Windows PowerShell window, as the person at the PC does: line by line, no script file."""
import queue
import re
import threading
import time

ESCAPES = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[=>()][A-Z0-9]?")
PROMPT = re.compile(r"PS [A-Z]:\\[^<>\r\n]*> ?$")


def clean(text):
    return ESCAPES.sub("", text)


def typed(text, answers=(), setup="", limit=300):
    """answers: (question, what is typed). Returns 0 or 1 as the window's own $? says, and only what came after the last Enter."""
    import winpty
    child = winpty.PtyProcess.spawn(["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass"], dimensions=(50, 2000))
    got, chunks, end = "", queue.Queue(), time.monotonic() + limit

    def read():
        while True:
            try:
                chunks.put(child.read(4096))
            except EOFError:
                chunks.put(None)
                return
    threading.Thread(target=read, daemon=True).start()

    def quiet(seconds):
        """Read until the window says nothing for a while."""
        nonlocal got
        while time.monotonic() < end:
            try:
                piece = chunks.get(timeout=seconds)
            except queue.Empty:
                return
            assert piece is not None, "the window closed: " + clean(got)[-900:]
            got += piece
        raise AssertionError("no answer in time: " + clean(got)[-900:])

    def prompt(start):
        while not PROMPT.search(clean(got[start:]).rstrip("\r\n")):
            quiet(0.5)
            assert time.monotonic() < end, "no prompt: " + clean(got[start:])[-900:]

    def enter(line):
        begin = len(got)
        child.write(line + "\r")
        quiet(0.5)
        prompt(begin)
        return clean(got[begin:])

    try:
        prompt(0)
        for line in setup.splitlines():
            enter(line)
        body, left = text.strip("\n"), list(answers)
        assert "\t" not in body
        for line in body.split("\n")[:-1]:
            child.write(line + "\r")
        child.write(body.split("\n")[-1])
        quiet(2)
        begin = seen = len(got)
        child.write("\r")
        while True:
            quiet(0.5)
            if left and left[0][0] in clean(got[seen:]):
                seen = len(got)
                word = left.pop(0)[1]
                child.write((word() if callable(word) else word) + "\r")  # a word may need something done first
            elif PROMPT.search(clean(got[begin:]).rstrip("\r\n")):
                break
        out = clean(got[begin:])
        said = re.findall(r"WINDOW_SAYS (True|False)", enter("'WINDOW_SAYS ' + $?"))
        assert len(said) == 1, said
        return int(said[0] != "True"), out
    finally:
        child.terminate(force=True)
