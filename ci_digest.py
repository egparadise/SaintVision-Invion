"""Run the production Java reader on a stopped synthetic H2 copy using a private pseudo-terminal."""
import os
import pty
import select
import subprocess
import time
from pathlib import Path


def digest(container,folder,label,password):
    folder=Path(folder)
    data=folder/(label+".mv.db")
    subprocess.run(["docker","cp",container+":/opt/keycloak/data/h2/keycloakdb.mv.db",str(data)],check=True)
    jar=folder/"h2.jar"
    output=folder/(label+".digest")
    # setsid + per-child controlling tty keeps JDBC inputs out of argv, env, files and logs.
    pid,fd=pty.fork()
    if pid==0:
        os.execlp("java","java","--class-path",str(jar),str(Path(__file__).with_name("HumanDigest.java").resolve()),str(data)[:-6],str(output))
    deadline=time.monotonic()+30
    try:
        for prompt,response in ((b"DB user:",b"fixturedb"),(b"DB password:",password.encode())):
            seen=b""
            while prompt not in seen and time.monotonic()<deadline:
                if select.select([fd],[],[],1)[0]:seen+=os.read(fd,4096)
            if prompt not in seen:raise RuntimeError("offline reader prompt unavailable")
            os.write(fd,response+b"\n")
        while time.monotonic()<deadline:
            child,code=os.waitpid(pid,os.WNOHANG)
            if child:
                pid=0
                if code or not output.is_file():raise RuntimeError("offline reader refused synthetic H2")
                return output.read_text()
            time.sleep(.1)
        raise RuntimeError("offline reader exceeded test window")
    finally:
        if pid:
            try:os.kill(pid,9);os.waitpid(pid,0)
            except ProcessLookupError:pass
        os.close(fd)
        data.unlink(missing_ok=True)

