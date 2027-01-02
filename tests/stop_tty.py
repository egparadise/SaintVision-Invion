"""Root of the disposable Linux. Pastes texts into one shell on a real terminal inside a host and answers its questions.
stdin: {"slot","user","pastes":[{"text","answers":[[regex, answer]],"limit"}]}. An answer may use {0}, {1} of its question."""
import fcntl, json, os, pty, re, select, subprocess, sys, termios, time

job = json.loads(sys.stdin.buffer.read())
home = "/root" if job["user"] == "root" else "/home/" + job["user"]
main, side = pty.openpty()
fcntl.ioctl(side, termios.TIOCSWINSZ, b"\x3c\x00\xfa\x00\0\0\0\0")
child = subprocess.Popen(job.get("argv") or ["docker", "exec", "-it", "-u", job["user"], "-w", home, "-e", "HOME=" + home, "-e", "TERM=xterm", job["slot"], "bash"],
                         stdin=side, stdout=side, stderr=side, start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
os.close(side)
out = []


def paste(n, text, answers, limit=180):
    mark, asked = f"TALK{n}", not answers and "start || exit" not in text and "종료 코드" not in text
    data = ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
    if asked:
        data += f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode()
    got, pos, end, left = b"", 0, time.time() + limit, list(answers)
    while time.time() < end:
        r, w, _ = select.select([main], [main] if data else [], [], .2)
        if w:
            data = data[os.write(main, data[:512]):]
        if r:
            try:
                got += os.read(main, 65536)
            except OSError:
                break
        if not data and not r and not asked:
            q = re.search(left[0][0].encode(), got[pos:]) if left else None
            if q:
                answer = left.pop(0)[1].format(*[g.decode() for g in q.groups()])
                time.sleep(.3)
                data, pos = (answer + "\r").encode(), len(got)
            elif re.search("종료 코드 \\d+[\r\n]".encode(), got[pos:]):
                data, asked = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode(), True
        m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
        if m:
            seen = got[:m.start()].split(b"\x1b[?2004l", 1)[-1].decode("utf-8", "replace")
            seen = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", seen).replace("\r", "")
            codes = re.findall(r"^종료 코드 (\d+)", seen, re.M)
            return dict(rc=int(codes[-1]) if codes else int(m[1]), out=seen)
    return dict(rc=124, out="NO END\n" + got[-3000:].decode("utf-8", "replace"))


time.sleep(1)
for n, row in enumerate(job["pastes"]):
    out.append(paste(n, row["text"], row.get("answers", []), row.get("limit", 180)))
    if out[-1]["rc"] == 124:
        break
child.kill()
sys.stdout.buffer.write(json.dumps(out).encode())
