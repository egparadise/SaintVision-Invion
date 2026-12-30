"""Build the reviewed regular-renewal pilot from its pinned operating source."""
import argparse
import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

BASE = "2c626540f495499423b707b063a6cab6a53e1be3af8c324f46af88a94ac8f652"
RESULT = "eded0f862a865cf468eba5b7cdcfa730cab51e77f7f9b43993e922ee0a790c24"


def build(source):
    if hashlib.sha256(source).hexdigest() != BASE:
        raise ValueError("operating pilot source digest differs")
    patch = Path(__file__).resolve().with_name("normal_renewal_pilot.patch")
    with TemporaryDirectory() as temporary:
        pilot = Path(temporary, "lan_pilot.py")
        pilot.write_bytes(source)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--whitespace=nowarn", str(patch)],
                       cwd=temporary, check=True)
        content = pilot.read_bytes()
    if hashlib.sha256(content).hexdigest() != RESULT:
        raise ValueError("assembled normal pilot digest differs")
    return content


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    content = build(args.source.read_bytes())
    with args.output.open("xb") as target:
        target.write(content)
    print(hashlib.sha256(content).hexdigest())
