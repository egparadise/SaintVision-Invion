"""Run the reviewed tool as it is, and lose the process before or right after its next lasting step."""
import os
import runpy
import subprocess
import sys

when, sys.argv = sys.argv[1], sys.argv[2:]
rename, run = os.rename, subprocess.run


def moved(a, b):
    if when == "after":
        rename(a, b)
    os._exit(137)


def ran(args, *more, **kw):
    removing = list(args[2:4]) == ["container", "rm"]
    if removing and when == "before":
        os._exit(137)
    got = run(args, *more, **kw)
    if removing:
        os._exit(137)
    return got


os.rename, subprocess.run = moved, ran
runpy.run_path(sys.argv[0], run_name="__main__")
