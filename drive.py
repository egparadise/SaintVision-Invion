"""Answer a program on a real terminal. answers: (regex, text or callable); each is used when its text appears."""
import os
import pty
import re
import select
import subprocess
import sys
import time


def drive(argv, answers, timeout=120, env=None):
    main, side = pty.openpty()
    child = subprocess.Popen(argv, stdin=side, stdout=side, stderr=side, close_fds=True, start_new_session=True,
                             env=env, preexec_fn=lambda: __import__("fcntl").ioctl(0, __import__("termios").TIOCSCTTY, 0))
    os.close(side)
    seen, rest, end = "", "", time.monotonic() + timeout
    left = list(answers)
    while time.monotonic() < end:
        ready, _, _ = select.select([main], [], [], 0.5)
        if ready:
            try:
                data = os.read(main, 65536)
            except OSError:
                # login(1) hangs its own terminal up once and opens it again
                if child.poll() is not None:
                    break
                time.sleep(0.1)
                continue
            if not data:
                break
            text = data.decode("utf-8", "replace")
            seen, rest = seen + text, rest + text
        elif child.poll() is not None:
            break
        for item in list(left):
            found = re.search(item[0], rest)
            if found:
                rest = rest[found.end():]
                value = item[1]() if callable(item[1]) else item[1]
                if value is not None:
                    time.sleep(0.2)
                    os.write(main, (value + "\n").encode())
                if len(item) < 3:       # a third value keeps the answer for every repeat
                    left.remove(item)
                break
    else:
        seen += "\nTIMEOUT"
        # The child may belong to root. Closing the terminal alone is not always enough.
        subprocess.run(["sudo", "-n", "pkill", "-KILL", "-s", str(child.pid)], stdin=subprocess.DEVNULL, capture_output=True)
    os.close(main)
    try:
        code = child.wait(20)
    except subprocess.TimeoutExpired:
        code, seen = 124, seen + "\nSTILL RUNNING"
    return code, seen


class Checks:
    ok = bad = 0

    def __call__(self, name, passed, detail=""):
        if passed:
            self.ok += 1
            print("ok  ", name, flush=True)
        else:
            self.bad += 1
            print("FAIL", name, "|", str(detail)[-700:], flush=True)

    def done(self, label):
        print("RESULT", label, f"ok={self.ok} bad={self.bad}")
        sys.exit(bool(self.bad))
