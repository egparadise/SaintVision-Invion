"""Optional PC4 to PC5 public first-release transfer. The signer runs separately."""
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

from cryptography.hazmat.primitives import serialization

from node_transition_approval import HEX, digest, require, secure
from renewal_relay import LIMIT, decode, protected, ssh

EXCHANGE = Path("/etc/saintvision/first-release-exchange")
ENTRY = "/opt/saintvision/first-release-endpoint"


def checked(raw, expected):
    from node_first_release_signing import review
    grant, _, key = review(raw, expected)
    pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    require(decode(raw)["replyKey"].encode("ascii") == pem, "noncanonical public reply key")
    return grant


def endpoint(action, expected):
    from node_first_release_signing import check_response
    from renewal_endpoint import put, read
    require(action in ("fetch", "return") and HEX.fullmatch(expected), "invalid request")
    os.umask(0o077)
    for folder in secure(EXCHANGE).iterdir():
        try:
            nonce = UUID(folder.name)
        except ValueError:
            continue
        if str(nonce) != folder.name or not (secure(folder) / "request.json").exists():
            continue
        raw = read(folder / "request.json")
        if digest(raw) != expected:
            continue
        require(checked(raw, expected)["nonce"] == folder.name, "wrong folder")
        if action == "fetch":
            sys.stdout.buffer.write(raw)
        else:
            answer = sys.stdin.buffer.read(LIMIT + 1)
            check_response(answer, expected)
            target = folder / "response.json"
            if target.exists():
                require(read(target) == answer, "conflicting response")
            else:
                put(target, answer)
        return
    raise ValueError("missing request")


def transfer(home, expected):
    from node_first_release_signing import check_response
    require(HEX.fullmatch(expected), "PC4 screen digest required")
    site = decode(protected(home / "relay.json").read_bytes())["hosts"]["node4"]
    cmd = [*ssh(site)[:-1], ENTRY]
    raw = subprocess.run([*cmd, "fetch", expected], stdin=subprocess.DEVNULL, capture_output=True,
                         timeout=15, check=True).stdout
    grant = checked(raw, expected)
    folder = protected(home) / ("first-" + expected)
    folder.mkdir(mode=0o700, exist_ok=True)
    source = protected(folder) / "request.json"
    if not source.exists():
        with source.open("xb") as out:
            out.write(raw)
    require(protected(source).read_bytes() == raw, "local request differs")
    response = folder / "response.json"
    if not response.exists():
        print('PC5 separate terminal: python tools/node_first_release_signing.py --folder '
              f'"{folder}" --request-sha256 {expected}', flush=True)
    deadline = datetime.fromisoformat(grant["expires"]).timestamp()
    while time.time() < deadline:
        if response.exists():
            with protected(response).open("rb") as stream:
                answer = stream.read(LIMIT + 1)
            if answer.endswith(b"}"):
                check_response(answer, expected)
                checked(raw, expected)
                subprocess.run([*cmd, "return", expected], input=answer, timeout=15,
                               capture_output=True, check=True)
                print("Sealed response delivered. Check PC4 issue result.")
                return
        time.sleep(0.2)
    raise TimeoutError("new request required")


if __name__ == "__main__":
    try:
        if os.name == "nt":
            from node_bootstrap_windows import TRUST
            expected, = sys.argv[1:]
            transfer(TRUST, expected)
        else:
            endpoint(*sys.argv[1:])
    except Exception as exc:
        print("STOP", type(exc).__name__, "Check PC4 issue. Retry only the same live request.", file=sys.stderr)
        sys.exit(1)
