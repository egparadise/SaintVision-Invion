"""Continuously sample Windows available physical memory. No service installation."""
import argparse
import ctypes
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time


class Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                ("remaining", ctypes.c_uint64 * 5)]


def sample():
    memory = Memory()
    memory.length = ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise ctypes.WinError()
    return memory.available // 1024**2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--valid-seconds", required=True, type=int)
    args = parser.parse_args()
    since = None
    while True:
        free = sample()
        tick = time.monotonic()
        if free >= 512:
            since = None
        elif since is None:
            since = tick
        observed = datetime.now(timezone.utc)
        receipt = dict(runId=args.run_id, observedAt=observed.isoformat(),
                       validUntil=(observed + timedelta(seconds=args.valid_seconds)).isoformat(),
                       pc5MemoryFreeMiB=free, pc5MemoryBelow512Seconds=0 if since is None else tick - since)
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(receipt), encoding="utf-8")
        tmp.replace(args.output)
        time.sleep(1)


if __name__ == "__main__":
    main()
