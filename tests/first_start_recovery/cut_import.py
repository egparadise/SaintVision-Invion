"""Run the manager's own import inside its container, and lose it at the n-th time something reached the disk."""
import os
import runpy
import sys

left, sys.argv = int(sys.argv[1]), ["/opt/saintvision/tools/pc5_linux.py", *sys.argv[2:]]
sys.path.insert(0, "/opt/saintvision/tools")
fsync = os.fsync


def lost(fd):
    global left
    fsync(fd)
    left -= 1
    if not left:
        os._exit(137)


os.fsync = lost
runpy.run_path(sys.argv[0], run_name="__main__")
