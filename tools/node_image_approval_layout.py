"""Compare the approval path metadata of built node images without starting them."""
import argparse
import hashlib
import json
from pathlib import PurePosixPath
import subprocess
import tarfile


LINK = "etc/saintvision/node-transition-approval"
TARGET = "/config/transition-approval"
DIRECTORIES = {"etc", "etc/saintvision"}


def layout_digest(archive):
    seen = {}
    with tarfile.open(fileobj=archive, mode="r|*") as stream:
        for item in stream:
            path = str(PurePosixPath(item.name))
            if path.startswith("/") or ".." in PurePosixPath(path).parts:
                raise ValueError("malformed image export")
            if path == "config" and item.isdir():
                continue
            if path.startswith("config/") or path.startswith("etc/saintvision/") and path != LINK:
                raise ValueError("unexpected approval material in image")
            if path not in DIRECTORIES and path != LINK:
                continue
            if path in seen or item.uid != 0 or item.gid != 0:
                raise ValueError("invalid image ownership or duplicate trust path")
            if path == LINK:
                if not item.issym() or item.linkname != TARGET:
                    raise ValueError("invalid image approval link")
            elif not item.isdir() or item.mode & 0o7777 != 0o755:
                raise ValueError("invalid image approval parent")
            seen[path] = [item.uid, item.gid, item.mode & 0o7777, item.linkname]
    if set(seen) != DIRECTORIES | {LINK}:
        raise ValueError("approval link or parent missing from image")
    return hashlib.sha256(json.dumps(seen, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def image_proof(reference):
    image_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", reference],
                                       text=True).strip()
    container = subprocess.check_output(["docker", "create", "--network", "none", image_id], text=True).strip()
    try:
        with subprocess.Popen(["docker", "export", container], stdout=subprocess.PIPE) as child:
            try:
                digest = layout_digest(child.stdout)
            finally:
                child.stdout.close()
            if child.wait() != 0:
                raise ValueError("image export incomplete")
    finally:
        subprocess.run(["docker", "rm", container], check=True, stdout=subprocess.DEVNULL)
    return {"image": image_id, "approvalPathSHA256": digest}


def compare(first, second):
    results = list(map(image_proof, (first, second)))
    if results[0]["approvalPathSHA256"] != results[1]["approvalPathSHA256"]:
        raise ValueError("test and deployment image approval paths differ")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("test_image")
    parser.add_argument("deployment_image")
    args = parser.parse_args()
    print(json.dumps(compare(args.test_image, args.deployment_image), sort_keys=True))
