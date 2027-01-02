"""NB-136c and NB-258b in an open Windows PowerShell window with the product's own signing tool and a synthetic profile."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from keys_windows import BLOCKS, REPO, TRUST, own_files
from screen import typed

MOVE = Path(os.environ["MOVE"])
PHRASE = "synthetic phrase 19"
ASK, KEY = "with SIGN: ", "key password: "


def sign(pin, lines, answers=(), repo=REPO):
    text = BLOCKS["NB-258b"]["text"]
    for old, new in {"'<승인된 Python의 절대 경로>'": f"'{sys.executable}'", "'<후보 저장소 폴더의 절대 경로>'": f"'{repo}'",
                     "'<NB-136b가 낸 해시>'": f"'{pin}'", "\n<NB-258a가 낸 줄>\n": f"\n{lines}\n"}.items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    begin = time.monotonic()
    code, out = typed(text, answers)
    print("SECONDS NB-258b with the typing and this test's own pauses %.1f" % (time.monotonic() - begin), flush=True)
    assert PHRASE not in out
    print("PASTED NB-258b", code, flush=True)
    return code, out


def refused(label, wanted, *args, **more):
    code, out = sign(*args, **more)
    assert code and wanted in out and "SVSIG1 " not in out, (label, code, out[-1500:])
    print("REFUSED NB-258b", label, flush=True)


CHECKED = "소유자, 권한, 링크 검사"


def everyone(how, path, rights=""):
    subprocess.run(["icacls", str(path), how, "*S-1-1-0" + rights], check=True, capture_output=True)


def main():
    own_files()
    os.environ.pop("PSModulePath", None)
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      foreach($d in @($r,(Join-Path $r 'writer-operator'))){ New-Item -ItemType Directory $d | Out-Null; icacls $d /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null }"""], check=True)
    pin, lines = (MOVE / "pin").read_text(), (MOVE / "lines").read_text()
    made = TRUST / ("stop-" + pin[:16])
    refused("no key yet", "정지 운영자 키가 없습니다", pin, lines)
    text = BLOCKS["NB-136c"]["text"].replace("<승인된 Python의 절대 경로>", sys.executable).replace("<후보 저장소 폴더의 절대 경로>", str(REPO))
    assert "<" not in text
    code, out = typed(text, [(KEY, PHRASE), (KEY, PHRASE)])
    assert code == 0 and re.search(r"keygen OK [0-9a-f]{64}", out), out[-1500:]
    print("OK NB-136c", flush=True)
    rows = lines.split("\n")
    head = rows[0].split(" ")
    other_sum = " ".join([head[0], head[1], "0" * 64])
    other_size = " ".join([head[0], str(int(head[1]) + 1), head[2]])
    for label, bad in (("a line is missing", rows[:1] + rows[2:]), ("a line in two", [rows[0], rows[1][:30], rows[1][30:]] + rows[2:]),
                       ("the last letter is cut", rows[:-1] + [rows[-1][:-1]]), ("a space at the end of a line", [rows[0], rows[1] + " "] + rows[2:]),
                       ("a space in the first line", [" " + rows[0]] + rows[1:]), ("an empty line at the end", rows + [""]),
                       ("no first line", rows[1:]), ("another letter", [rows[0], ("B" if rows[1][0] == "A" else "A") + rows[1][1:]] + rows[2:]),
                       ("another sum", [other_sum] + rows[1:]), ("another length", [other_size] + rows[1:])):
        refused(label, "나뉘었거나 잘렸거나", pin, "\n".join(bad))
    refused("another hash", "NB-136b가 낸 해시와 다릅니다", "0" * 64, lines)
    assert not made.exists()
    refused("the person does not agree", "서명 파일이 만들어지지 않았습니다", pin, lines, [(ASK, "no")])
    refused("wrong password", "서명 파일이 만들어지지 않았습니다", pin, lines, [(ASK, "SIGN"), (KEY, "not the phrase at all")])
    assert {p.name for p in made.iterdir()} == {"stopped.json"}
    big, size = (MOVE / "big").read_text(), (MOVE / "big-pin").read_text()
    refused("the largest record reads to the question, and the person does not agree", "서명 파일이 만들어지지 않았습니다", size, big, [(ASK, "no")])
    print("FACT the largest record was pasted in", big.count("\n") + 1, "lines", flush=True)
    other = Path(os.environ["RUNNER_TEMP"]) / "other"  # a signing command that stops after the file was written
    shutil.copytree(REPO / "tools", other / "tools")
    (other / "tools/node_writer_evidence.py").write_text("import sys, pathlib\n(pathlib.Path(sys.argv[3]) / 'stopped.sig').write_bytes(bytes(64))\nsys.exit(1)\n")
    refused("the command failed and left a file", "서명 파일이 남아 있습니다", pin, lines, repo=other)
    (made / "stopped.sig").unlink()
    everyone("/grant", made, ":(OI)(CI)R")
    refused("others can read the folder", CHECKED, pin, lines)
    everyone("/remove:g", made)
    code, out = sign(pin, lines, [(ASK, "SIGN"), (KEY, PHRASE)])
    shape = r"(SVSIG1 88 [0-9a-f]{64})\r?\n([A-Za-z0-9+/]{64})\r?\n([A-Za-z0-9+/]{22}==)\r?\n"
    found = re.search(shape, out)
    assert code == 0 and "sign OK " + pin in out and found, out[-1500:]
    code, again = sign(pin, lines)
    assert code == 0 and "SIGNED_BEFORE" in again and "SIGNED_BEFORE" not in out and re.search(shape, again).groups() == found.groups() and ASK not in again, again[-1500:]
    print("OK NB-258b and once more without signing again", flush=True)
    for name in ("stopped.sig", "stopped.json"):
        everyone("/grant", made / name, ":R")
        refused("others can read " + name, CHECKED, pin, lines)
        everyone("/remove:g", made / name)
    os.link(made / "stopped.sig", TRUST / "second.sig")
    refused("the signature has a second name", CHECKED, pin, lines)
    (TRUST / "second.sig").unlink()
    real = (made / "stopped.json").read_bytes()
    (made / "stopped.json").write_bytes(real[:-1])
    refused("the placed record differs", "놓인 증거가 다릅니다", pin, lines)
    (MOVE / "sig").write_text("\n".join(found.groups()), newline="\n")
    for name in ("operator.pub", "operator.spki-sha256"):
        (MOVE / name).write_bytes((TRUST / "writer-operator" / name).read_bytes())
    print("stop windows PASS")


if __name__ == "__main__":
    main()
