"""The same tool, with a wait that ends one tick of the coarse clock too early."""
import runpy
import sys
import time

sys.path.insert(0, "tools")
whole = time.sleep
time.sleep = lambda s: whole(s - 0.016 if s == 60 else s)
sys.argv[0] = "tools/node_offline_renewal.py"
runpy.run_path(sys.argv[0], run_name="__main__")
