"""NB-261 with NB-235c on Windows PowerShell: the owner stops the other containers, signs, and starts them again. docker.exe is a stand-in."""
import json
import os
from pathlib import Path
import subprocess
import sys

import boot_windows as boot
from boot_windows import NODE, NODE5, TEMP, paste

OWN, ONE, TWO, NEW = (c * 64 for c in "de1f")


def main():
    os.environ.pop("PSModulePath", None)
    here = boot.engine()
    product = TEMP / "stand-in"
    (product / "tools").mkdir(parents=True)
    (product / "tools/pc5_manager.py").write_text(f"import sys\nassert sys.argv[1:] == ['start']\nopen({str(here / 'on')!r}, 'a').write({OWN + chr(10)!r})\n", encoding="utf-8")
    log = lambda: (here / "log").read_text()

    def on(*ids):
        (here / "on").write_text("".join(i + "\n" for i in ids))

    def about(id, path, args=(), name="/work", **state):
        state = {**dict(Status="running", Running=True, Paused=False, Restarting=False), **state}
        (here / ("inspect-" + id)).write_text(json.dumps([dict(Id=id, Name=name, Path=path, Args=list(args), State=state, Config=dict(Image="tool:1", Env=["SECRET=never-shown"]), HostConfig=dict(RestartPolicy=dict(Name="no" if id == OWN else "always")))]))

    def others(step, line="none", node=NODE5):
        code, out = paste("NB-261", {"look 또는 back": step, "따로 적어 둔 node5의 노드 ID": node, "back이면 look의 마지막 줄 전체. look이면 none": line})
        assert "never-shown" not in out
        return code, out.replace("\r", "")

    def five(step):
        return paste("NB-235c", {"stop, check, start 가운데 하나": step, "승인된 Python의 절대 경로": sys.executable, "후보 저장소 폴더의 절대 경로": product, "따로 적어 둔 node5의 노드 ID": NODE5})

    def no(label, got, said):
        assert got[0] and said in got[1].replace("\n", "") and "PC5_OTHERS_BACK" not in got[1], (label, got[1][-800:])
        print("REFUSED", label, flush=True)
    about(OWN, "/inv-node", ["--node", NODE5], "/saintvision-node5")
    about(ONE, "/usr/bin/app", name="/first-app")
    about(TWO, "/usr/bin/db", name="/second-app")
    about(NEW, "/usr/bin/other", name="/later")
    on(OWN, ONE, TWO)
    line = "PC5_OTHERS " + " ".join(sorted((ONE, TWO)))
    code, out = others("look")
    assert code == 0 and line in out.replace("\n", "") and "first-app" in out and "second-app" in out and "saintvision-node5" not in out, out[-900:]
    code, out = five("stop")
    assert code and "아무것도 멈추지" in out and " stop " not in log(), out[-600:]
    print("REFUSED NB-235c stop while the others run", flush=True)
    for label, state in (("paused", dict(Status="paused", Paused=True)), ("restarting", dict(Status="restarting", Restarting=True)), ("no word about the state", dict(Running=None))):
        about(ONE, "/usr/bin/app", name="/first-app", **state)
        code, out = others("look")
        assert code and ONE[:12] in out and "PC5_OTHERS " not in out, (label, out[-800:])
        print("REFUSED look", label, flush=True)
    about(ONE, "/usr/bin/app", name="/first-app")
    on(OWN)  # the owner's own hand in Docker Desktop
    code, out = others("look")
    assert code == 0 and "PC5_OTHERS_NONE" in out, out[-600:]
    code, out = five("stop")
    assert code == 0 and "PC5_NODE_OFF" in out, out[-600:]
    on(ONE)  # one came back by itself: no key is used
    code, out = five("check")
    assert code and "PC5_NODE_OFF" not in out, out[-600:]
    print("REFUSED NB-235c check after one came back", flush=True)
    on()
    code, out = five("start")
    assert code == 0 and "PC5_NODE_ON" in out, out[-600:]
    no("none is back", others("back", line), "아직 켜지지 않았습니다")
    on(OWN, ONE)
    no("one is missing", others("back", line), TWO[:12])
    on(OWN, ONE, TWO)
    for label, state in (("paused", dict(Status="paused", Paused=True)), ("restarting", dict(Status="restarting", Restarting=True))):
        about(TWO, "/usr/bin/db", name="/second-app", **state)
        no(label, others("back", line), TWO[:12])
    about(TWO, "/usr/bin/db", name="/second-app")
    code, out = others("back", line)
    assert code == 0 and "PC5_OTHERS_BACK 2" in out and "새로 켜진 것" not in out, out[-600:]
    on(OWN, ONE, TWO, NEW)
    code, out = others("back", line)
    assert code == 0 and "PC5_OTHERS_BACK 2" in out and "later" in out, out[-600:]
    no("the line of look is missing", others("back"), "look의 마지막 줄")
    no("one number twice", others("back", "PC5_OTHERS " + ONE + " " + ONE), "같은 번호가 두 번")
    no("a line for look", others("look", line), "look의 마지막 줄")
    no("another node program", others("look", node=NODE), "다른 노드 프로그램")
    (here / "down").touch()
    no("Docker Desktop cannot be read", others("look"), "읽지 못했습니다")
    (here / "down").unlink()
    asked = [row.split(" ", 2)[1] for row in log().splitlines()]
    assert set(asked) <= {"ps", "inspect", "stop"} and [row for row in log().splitlines() if " stop " in row] == [f"--host=npipe:////./pipe/dockerDesktopLinuxEngine stop -t 60 {OWN}"]
    print("others windows PASS")


if __name__ == "__main__":
    main()
