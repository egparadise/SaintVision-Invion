"""Check terminal input handling with a harmless call marker."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import termios

rows = json.loads(Path(__file__).with_name("shell_cases.json").read_bytes())
setup = rows["helpers"]["text"]
for key in ("revoke","record"):
    for case, reply in (("different","previous"),("blank",""),("queued","selected"),("pipe",None)):
        master, slave = os.openpty()
        def session():
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
        try:
            if reply is not None:
                os.write(master, (reply+"\n").encode())
            else:
                os.write(master,b"\x04")
            command = rows[key]["text"].replace("'<NODE>'","'selected'").replace("'<REASON>'","'cessation-of-operation'")
            for f in rows[key]["fields"]:
                command = command.replace("'<"+f+">'","'"+str(Path(__file__).resolve())+"'")
            command = setup + """
fake() {
  if [[ $1 == -I ]]; then echo selected; else echo CALLED; fi
}
PYTHON_BIN=fake
NORMAL=placeholder
STATE=placeholder
REVOKE_NODE=previous
WITHDRAW_NODE=previous
node=previous
""" + command
            p = subprocess.run(["bash","-c",command],input=b"selected\n",stdout=subprocess.PIPE,
                               stderr=slave,pass_fds=(slave,),preexec_fn=session,timeout=5)
            called = b"CALLED\n" in p.stdout
            assert b"previous" not in p.stdout and (p.returncode == 0) == called
            if case != "queued":
                assert not called
            print("terminal",key,case,"called" if called else "blocked",flush=True)
        finally:
            os.close(master)
            os.close(slave)
