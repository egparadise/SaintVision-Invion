"""Write a deterministic linux/amd64 scratch image from one compiled executable."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(doc):
    return json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()


def archive(files, *, trust_layout=False):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as output:
        if trust_layout:
            for name in ("etc", "etc/saintvision"):
                entry = tarfile.TarInfo(name)
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o755
                output.addfile(entry)
            link = tarfile.TarInfo("etc/saintvision/node-transition-approval")
            link.type = tarfile.SYMTYPE
            link.linkname = "/config/transition-approval"
            link.mode = 0o777
            output.addfile(link)
        for name, (payload, mode) in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.mode = mode
            entry.size = len(payload)
            output.addfile(entry, io.BytesIO(payload))
    return buffer.getvalue()


def pack(rootfs, config, repository, revision):
    """One layer and its config as a loadable OCI archive, and the hashes to approve."""
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Full source revision required")
    media = "application/vnd.oci.image."
    files = {}

    def blob(raw, kind):
        sha = digest(raw)
        files["blobs/sha256/" + sha] = raw, 0o644
        return {"mediaType": media + kind, "digest": "sha256:" + sha, "size": len(raw)}

    layer = blob(rootfs, "layer.v1.tar")
    labels = dict(config.get("Labels", {}), **{"org.opencontainers.image.revision": revision})
    config = blob(encode({
        "architecture": "amd64", "os": "linux",
        "config": dict(config, Labels=labels),
        "rootfs": {"type": "layers", "diff_ids": [layer["digest"]]},
    }), "config.v1+json")
    manifest = blob(encode({"schemaVersion": 2, "mediaType": media+"manifest.v1+json",
                            "config": config, "layers": [layer]}), "manifest.v1+json")
    tag = "localhost/" + repository + ":" + revision
    files["oci-layout"] = encode({"imageLayoutVersion": "1.0.0"}), 0o644
    index = dict(manifest, annotations={"org.opencontainers.image.ref.name": tag, "io.containerd.image.name":tag})
    files["index.json"] = encode({"schemaVersion": 2, "manifests": [index]}), 0o644
    def path(blob):
        return "blobs/sha256/" + blob["digest"].split(":")[1]
    files["manifest.json"] = encode([{"Config":path(config),"Layers":[path(layer)],"RepoTags":[tag]}]), 0o644
    data = archive(files)
    return data, dict(revision=revision,tag=tag,platform="linux/amd64",archive=digest(data),
                      imageId=config["digest"],manifest=manifest["digest"])


def image(binary, revision):
    from node_image_approval_layout import layout_digest
    rootfs = archive({"inv-node": (binary, 0o755)}, trust_layout=True)
    with io.BytesIO(rootfs) as stream:
        layout_hash = layout_digest(stream)
    data, metadata = pack(rootfs, {"Entrypoint": ["/inv-node"]}, "sv-node-candidate", revision)
    return data, dict(metadata, executable=digest(binary), approvalPathSHA256=layout_hash)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary",type=Path)
    parser.add_argument("revision")
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    data,metadata=image(args.binary.read_bytes(),args.revision)
    args.output.mkdir(exist_ok=False)
    (args.output/"node-image.tar").write_bytes(data)
    (args.output/"evidence.json").write_bytes(encode(metadata))
