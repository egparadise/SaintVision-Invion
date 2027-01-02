"""NB-158 show with a person's two answers: q at the end of the list, then CANCEL_OK. Nothing writes the answer for the block."""
import os, pty, re, select, tempfile, time

ANSWERS = (("다 보셨으면 q", "q"), ("HOLD 를 적으세요: ", "CANCEL_OK\n"))


def show(script, limit=120):
    with tempfile.NamedTemporaryFile("w", suffix=".bash", encoding="utf-8") as f:
        f.write(script); f.flush()
        pid, fd = pty.fork()
        if not pid: os.execve("/bin/bash", ["bash", f.name], dict(os.environ, TERM="xterm", LC_ALL="C.UTF-8"))
        out, told, end = b"", 0, time.monotonic() + limit
        while True:
            if not select.select([fd], [], [], max(0, end - time.monotonic()))[0]: raise TimeoutError("show")
            try: part = os.read(fd, 65536)
            except OSError: break
            if not part: break
            out += part
            if told < 2 and ANSWERS[told][0] in out.decode("utf-8", "replace"):
                os.write(fd, ANSWERS[told][1].encode()); told += 1
        status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]); os.close(fd)
    text = out.decode("utf-8", "replace")
    if status or told != 2 or not re.search("OLD_RUNS_ANSWER CANCEL_OK", text): raise RuntimeError(f"show {status} {told}")
    return text
