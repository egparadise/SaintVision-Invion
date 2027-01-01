"""Fetch only pinned Docker Hub inputs for disposable Linux CI jobs.

Google's public Docker Hub cache is opportunistic, never a source of new pins.
https://docs.cloud.google.com/artifact-registry/docs/pull-cached-dockerhub-images
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

# Keys are local build/run aliases, never pull targets.
PINS = {
    "postgres:16": "8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084",
    "postgres:16-alpine": "e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93",
    "pgvector/pgvector:pg16": "e6d8e5e37ceb25639628e11ca011b90ff6f2b7beb9c2698b2575f3b0038a4c30",
    "alpine:3.21": "bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab",
    "alpine:3": "deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e",
    "python:3.12-alpine": "3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc",
    "python:3.12-slim": "df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76",
    "python:3.12-bookworm": "1881c05f01b230414fa4b1fc23f0ac4890a34d1ebdfddbf8e06324dc0bf02ff3",
    "nginx:alpine": "25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8",
    "nginx:1.27-alpine": "65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10",
    "curlimages/curl:8.12.1": "94e9e444bcba979c2ea12e27ae39bee4cd10bc7041a472c4727a558e213744e6",
    "docker/dockerfile:1": "572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183",
}


def references(key):
    if key in PINS:
        key = key.split(":")[0] + "@sha256:" + PINS[key]
    short = key.removeprefix("docker.io/").removeprefix("library/")
    if not re.fullmatch(r"(?:[a-z0-9][a-z0-9_-]*/)?[a-z0-9][a-z0-9_.-]*@sha256:[a-f0-9]{64}", short):
        raise ValueError("expected a pinned Docker Hub reference or a known CI lock key")
    path = short if "/" in short else "library/" + short
    return short, "mirror.gcr.io/" + path


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=180)


def inspect(ref):
    proc = docker("image", "inspect", ref)
    if proc.returncode:
        raise ValueError(f"cannot inspect {ref}")
    (image,) = json.loads(proc.stdout)
    if (image["Os"], image["Architecture"]) != ("linux", "amd64"):
        raise ValueError(f"unexpected platform for {ref}")
    return image


def fetch(key, *, canonical=False):
    hub, mirror = references(key)
    for attempt, ref in enumerate((hub, hub, hub, mirror), 1):
        print(f"CI pull attempt={attempt} source={ref}", file=sys.stderr, flush=True)
        try:
            if ref == hub:
                proc = subprocess.CompletedProcess(["docker", "pull", ref], 1, "", "Request blocked")
            else:
                proc = docker("pull", "--platform", "linux/amd64", ref)
        except subprocess.TimeoutExpired:
            reason = "timeout"
        else:
            if not proc.returncode:
                break
            reason = next((s for s in ("Request blocked", "429", "manifest unknown",
                         "not found", "denied", "timeout") if s in proc.stderr), f"exit={proc.returncode}")
            if any(s in proc.stderr.lower() for s in ("digest mismatch", "digest did not match", "digest verification failed")):
                raise ValueError("pull reported digest mismatch")
        print(f"CI pull failed: {reason}", file=sys.stderr)
        if attempt < 3:
            time.sleep(2 ** attempt)
    else:
        raise ValueError(f"Hub retries exhausted and Google cache unavailable for {hub}")

    image = inspect(ref)
    allowed = {ref}
    if ref == hub:
        allowed.update(("docker.io/" + hub, mirror.replace("mirror.gcr.io/", "docker.io/"),
                        mirror.removeprefix("mirror.gcr.io/")))
    if not allowed.intersection(image.get("RepoDigests") or []):
        raise ValueError(f"repository or digest mismatch for {ref}")
    if key in PINS:
        if docker("tag", ref, key).returncode or inspect(key)["Id"] != image["Id"]:
            raise ValueError(f"could not verify local alias {key}")
    elif canonical and ref != hub:
        # Some production checks require the original repository, not just its bytes.
        try:
            original = inspect(hub)
        except ValueError as exc:
            raise ValueError(f"verified mirror cannot satisfy required canonical name {hub}") from exc
        if original["Id"] != image["Id"]:
            raise ValueError(f"canonical reference unavailable for {hub}")
    print(f"CI verified source={ref} retries={attempt - 1}", file=sys.stderr)
    return ref


# Only these outputs can be written to the next step. Never derive an environment
# variable name from a command-line argument or from registry output.
OUTPUTS = {
    "coollabsio/minio": "MINIO_IMAGE",
    "python": "SV_CI_WORKLOAD",
    "golang": "SV_CI_GOLANG",
    "node": "SV_CI_NODE",
    "nginx": "SV_CI_NGINX",
}


def github_images(keys):
    lines = []
    for key in keys:
        hub, mirror = references(key)
        name = OUTPUTS.get(hub.split("@")[0])
        if key not in PINS and not name:
            raise ValueError(f"no CI consumer for {hub}")
        ref = fetch(key)
        if name and (key not in PINS or key == "nginx:1.27-alpine"):
            # Retain the original spelling on a Hub hit, including docker.io/.
            actual = ref if ref == mirror or key in PINS else key
            lines.append(f"{name}={actual}\n")
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as stream:
        stream.writelines(lines)


def render_recipe(text, env):
    """Redirect only pinned FROM lines in a disposable copy, never the checkout."""
    def resolve(match):
        source = match[1]
        repo, digest = source.split("@")
        key = repo.split(":")[0] + "@" + digest
        hub, mirror = references(key)
        name = OUTPUTS[hub.split("@")[0]]
        actual = env.get(name)
        if actual is None or actual == hub:
            return match[0]
        if actual != mirror:
            raise ValueError(f"wrong repository or digest in {name}")
        return "FROM " + actual

    return re.sub(r"^FROM (\S+@sha256:\S+)", resolve, text, flags=re.MULTILINE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--github-env", action="store_true", help="pass verified CI references to later steps")
    mode.add_argument("--render", action="store_true", help="print a temporary Dockerfile using verified references")
    mode.add_argument("--ref", action="store_true", help="emit exact verified pull reference")
    parser.add_argument("images", nargs="+")
    args = parser.parse_args()
    if args.github_env:
        return github_images(args.images)
    if args.render:
        if len(args.images) != 1:
            parser.error("--render requires one Dockerfile")
        print(render_recipe(Path(args.images[0]).read_text(encoding="utf-8"), os.environ), end="")
        return
    if args.ref and len(args.images) != 1:
        parser.error("--ref requires exactly one image")
    for key in args.images:
        ref = fetch(key, canonical=not args.ref)
        if args.ref:
            print(ref)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(f"CI image preparation failed: {error}")
