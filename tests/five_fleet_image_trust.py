"""Exercise both image recipes and their independently installed approval trust on Linux CI."""
import os
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from ci_images import render_recipe
from install_node_approval_public import install
from node_image_approval_layout import compare
from node_transition_material import spki


def main(work):
    if os.geteuid() != 0 or work.parent != Path("/var/lib") or not work.name.startswith("sv-fixture-"):
        raise ValueError("dedicated root-owned CI fixture required")
    work.mkdir(mode=0o755)
    config = work / "config"
    config.mkdir(mode=0o755)
    pub = Ed25519PrivateKey.generate().public_key()
    pem = pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = spki(pub)
    trust = config / "transition-approval"
    outside = work / "preserved"
    outside.write_bytes(b"preserve")
    trust.symlink_to(outside)
    try:
        install(config, pem, pin)
    except FileExistsError:
        assert trust.is_symlink() and outside.read_bytes() == b"preserve"
    else:
        raise AssertionError("installer replaced a symlink")
    trust.unlink()
    try:
        install(config, pem, "0"*64)
    except ValueError:
        assert not trust.exists()
    else:
        raise AssertionError("installer accepted a different confirmed public key")
    install(config, pem, pin)
    binary = work / "inv-node"
    checker = work / "trust.test"
    env = dict(os.environ, CGO_ENABLED="0")
    for command in (["go","build","-trimpath","-o",str(binary),"./cmd/inv-node"],
                    ["go","test","-tags","fleettrustfixture","-c","-o",str(checker),"./cmd/inv-node"]):
        subprocess.run(command, cwd=ROOT/"services/node-agent", env=env, check=True)
    # Only the executable belongs in the runtime build context.
    context = work / "build"
    context.mkdir()
    os.link(binary, context / "inv-node")
    refs = []
    for name, context_path in (("Dockerfile.node", context), ("Dockerfile.node.transition-remote", ROOT)):
        recipe = work / name
        recipe.write_text(render_recipe((ROOT/"deploy/lan"/name).read_text(), os.environ))
        identifier = subprocess.check_output(
            ["docker","build","--quiet","-f",str(recipe),str(context_path)],
            text=True).strip().splitlines()[-1]
        refs.append(identifier)
    from package_node_candidate import image
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    data, metadata = image(binary.read_bytes(), revision)
    subprocess.run(["docker", "load"], input=data, check=True)
    refs.append(metadata["tag"])
    import json
    for candidate in refs[1:]:
        evidence = compare(refs[0], candidate)
        assert all(row["approvalPathSHA256"] == metadata["approvalPathSHA256"] for row in evidence)
        print(json.dumps(evidence, sort_keys=True), flush=True)

    def verify(image, expected, readonly=True):
        mount = f"type=bind,src={config},dst=/config" + (",readonly" if readonly else "")
        subprocess.run(["docker","run","--rm","--network","none","--user","1000:1000",
                        "--read-only","--cap-drop","ALL","--security-opt","no-new-privileges",
                        "--mount",mount,"--mount",f"type=bind,src={checker},dst=/check,readonly",
                        "--entrypoint","/check","-e","SYNTHETIC_APPROVAL_MOUNT="+expected,
                        image,"-test.run=^TestInstalledFixedApprovalTrust$","-test.v"], check=True)

    for ref in refs:
        verify(ref, "valid")
        verify(ref, "writable-config", readonly=False)
    intact = config / "independent"
    trust.rename(intact)
    for ref in refs:
        verify(ref, "dangling")
    trust.symlink_to("independent", target_is_directory=True)
    for ref in refs:
        verify(ref, "redirected")
    trust.unlink()
    intact.rename(trust)
    (trust / "operator.pub").unlink()
    for ref in refs:
        verify(ref, "missing-key")
    (trust / "operator.pub").symlink_to("operator.spki-sha256")
    for ref in refs:
        verify(ref, "missing-key")
    assert outside.read_bytes() == b"preserve"


if __name__ == "__main__":
    main(Path(sys.argv[1]))
