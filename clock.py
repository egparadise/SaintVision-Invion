"""How often does 60 seconds of sleep look shorter than 60 on the clock the confirm step compares with?"""
import sys
import threading
import time

print(sys.version.split()[0], time.get_clock_info("monotonic"), "up", round(time.monotonic()), flush=True)
found = []


def one(seconds):
    start = time.monotonic()
    time.sleep(seconds)
    found.append((seconds, time.monotonic() - start))


def show(name):
    low = [b for a, b in found if b < a]
    print("CLOCK", name, "samples", len(found), "below", len(low), "smallest", repr(min(b - a for a, b in found)), flush=True)
    found.clear()


for _ in range(160):      # an idle computer, one waiter, whole ticks of the coarse clock
    one(0.625)
show("idle 0.625 s")
for turn in range(3):
    waiting = []
    for _ in range(1000):
        waiting.append(threading.Thread(target=one, args=(60,)))
        waiting[-1].start()
        time.sleep(0.017)
    for x in waiting:
        x.join()
    show("60 s")
