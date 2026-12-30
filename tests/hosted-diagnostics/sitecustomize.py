"""Diagnostic branch only. Publish code locations and enumerated labels, never raw subprocess data."""
import os
from pathlib import Path
import re
import subprocess
import sys
import traceback

LOG = "/var/lib/transition-interruption/diagnostic.log"
sources = {p.name for top in ("tests","tools","deploy") for p in (Path("/var/lib/transition-interruption/product")/top).rglob("*.py")}
sources.add("node_five_fleet_harness.py")
commands = {"python","python3","git","docker","age","go","ssh","psql","pg_dump","sudo","unshare"}
actions = {"build","inspect","run","exec","create","start","stop","cp","load","export","image","version"}
errors = {"ValueError","RuntimeError","AssertionError","HarnessError","PermissionError","FileNotFoundError",
          "ModuleNotFoundError","CalledProcessError","SyntaxError","UndefinedTable","OperationalError","NameError",
          "TypeError","KeyError","ImportError","AttributeError","IndexError","TimeoutExpired"}
def record(message):
    with open(LOG,"a",encoding="ascii") as stream:
        print(message,file=stream)
def error_name(name):
    return name if name in errors else "other-exception"
def location(frames):
    return " ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames if Path(f.filename).name in sources)
def handle(cls,exc,tb):
    record(error_name(cls.__name__)+" "+location(traceback.extract_tb(tb)))
    sys.__excepthook__(cls,exc,tb)
sys.excepthook=handle
original=subprocess.run
def measured(*args,**kwargs):
    value=original(*args,**kwargs)
    if value.returncode:
        argv=value.args if isinstance(value.args,(list,tuple)) else []
        name=Path(str(argv[0])).name if argv else ""
        label=name if name in commands else "other-command"
        if argv and name=="docker" and len(argv)>1 and str(argv[1]) in actions:
            label+=" "+str(argv[1])
        label+=" "+" ".join(Path(str(x)).name for x in argv[1:3] if Path(str(x)).name in sources)
        record(label+" exit="+str(int(value.returncode))+" "+location(traceback.extract_stack()))
        for raw in (value.stderr,value.stdout):
            if not isinstance(raw,(bytes,str)): continue
            data=raw.decode(errors="replace") if isinstance(raw,bytes) else raw
            for file,line in re.findall(r'File "([^"\n]+)", line (\d+)',data):
                if Path(file).name in sources: record(f"{Path(file).name}:{int(line)}")
            if any(Path(str(arg)).name == "node_first_record_command.py" for arg in argv[:2]):
                refusal=re.fullmatch(r"First-record admission refused \(([A-Za-z0-9_]+)\)\.",data.strip())
                if refusal:
                    code=refusal[1]
                    if code in errors or any(('"'+code+'"') in (Path(__file__).resolve().parents[2]/"tools"/file).read_text()
                            for file in ("node_first_record.py","node_restore_guard.py","node_first_record_command.py")):
                        record("first record: "+code)
            for phrase in ("permission denied","public.projects","Issuance is on HOLD","no space left on device",
                           "not a git repository","syntax error at or near","No module named","not found"):
                if phrase in data: record(phrase)
    return value
subprocess.run=measured

# Save only fence positions in a private runner file. Never publish raw WAL.
if Path(sys.argv[0]).name == "node_first_record_command.py":
    def fence_trace(frame, event, arg):
        if event == "return" and frame.f_code.co_name == "_fence_for" and isinstance(arg, tuple):
            with open("/var/lib/transition-interruption/fence-positions", "a") as output:
                print(arg[1], file=output)
    sys.setprofile(fence_trace)
