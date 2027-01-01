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
up = time.monotonic()
mark = next(2 ** k for k in range(6, 30) if 2 ** k > up + 62)
if mark - up < 1100:      # the difference rounds differently when the clock passes a power of two during the wait
    time.sleep(mark - up - 62)
    print("CLOCK passing", mark, "s since the start of this computer", flush=True)
waiting = []
for _ in range(2000):
    waiting.append(threading.Thread(target=one, args=(60,)))
    waiting[-1].start()
    time.sleep(0.03)
for x in waiting:
    x.join()
show("60 s")
