"""Print only repository source locations and allowlisted exception classes from private CI stderr."""
import re
import sys
from pathlib import Path


def locations(stream, root):
    sources = {p.name for parent in ("tools", "tests") for p in (root / parent).glob("*.py")}
    frame = re.compile(r'^ *File "([^"]+)", line ([0-9]{1,6}), in ')
    error = re.compile(r"^(?:[A-Za-z_]+[.])*(ValueError|AssertionError|KeyError|"
                       r"FileNotFoundError|ImportError|RuntimeError|CalledProcessError|"
                       r"TimeoutExpired|PermissionError|AttributeError|TypeError|SyntaxError):")
    for line in stream:
        match = frame.match(line)
        if match and Path(match[1]).name in sources:
            print(f"{Path(match[1]).name}:{match[2]}")
        match = error.match(line)
        if match:
            print(match[1])


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", errors="replace") as private:
        locations(private, Path(__file__).resolve().parents[1])
