"""Inside the networkless tool only. Publish the original two files without reserialization."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import founding_prepare as founding


def main():
    original, pin, archive, image = sys.argv[1:]
    os.umask(0o077)
    backup = Path(original)
    backup.mkdir(parents=True, mode=0o700)
    for name, expected in (("manifest.json", pin), ("snapshot.dump", archive)):
        raw = (Path("/copy") / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("input changed")
        with (backup / name).open("xb") as stream:
            stream.write(raw)
    out = Path("/proof/verified")
    os.environ["PC4_FOUNDING"] = "1"
    try:
        founding.restore(SimpleNamespace(backup=backup, out=out, image=image))
    except Exception as error:
        print("Failed stage:", getattr(error, "report", {}).get("failedStage"), type(error).__name__,
              file=sys.stderr)
        raise
    _, _, receipt, _ = founding.verified_restore(out)
    if receipt["worktreeDirty"] or receipt["postgresImage"] != image:
        raise ValueError("verification environment differs")
    print(json.dumps({n: base64.b64encode((out / n).read_bytes()).decode("ascii")
                      for n in ("witness.json", "result.json")}))


if __name__ == "__main__":
    main()
