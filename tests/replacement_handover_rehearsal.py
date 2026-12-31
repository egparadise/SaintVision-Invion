"""Run the packaged replacement steps in a disposable rehearsal. Operators get a refusal instead.

usage: replacement_handover_rehearsal.py PATH_TO_PACKAGED_node_fleet_handover.py [arguments]
"""
from pathlib import Path
import sys


def main():
    target = Path(sys.argv.pop(1)).resolve()
    sys.path[0] = str(target.parent)
    import node_fleet_handover
    if Path(node_fleet_handover.__file__).resolve() != target:
        raise SystemExit("unexpected handover program")
    try:
        node_fleet_handover.replacement_steps()
    except Exception as error:
        raise SystemExit(f"Fleet handover failed ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
