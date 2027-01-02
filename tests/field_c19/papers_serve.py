"""The serving side of the approved transfer tool, for one connection. Its own main() runs on Linux only; serve() is the same code."""
import sys

home, role = sys.argv[1:]
sys.path.insert(0, home)
import issuance_transfer  # noqa: E402

issuance_transfer.serve(role, sys.stdin.buffer, sys.stdout.buffer)
