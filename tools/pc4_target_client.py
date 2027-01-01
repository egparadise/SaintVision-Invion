#!/opt/verify/bin/python
"""Client for the private single-target broker. No Docker API access."""
import json
import os
import re
import socket
import sys


def main():
    if sys.argv[1] == "run":
        # The database always gets the host's fixed empty socket directory.
        match = re.fullmatch(r"type=bind,src=(/tmp/tmp[a-z0-9_]+/socket),dst=/socket", sys.argv[7])
        if not match:
            return 1
        os.rmdir(match[1])
        os.symlink("/run/pg", match[1])
        sys.argv[7] = "type=bind,src=/run/pg,dst=/socket"
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(120)
        channel.connect("/run/verify/control")
        channel.sendall(json.dumps(sys.argv[1:]).encode())
        channel.shutdown(socket.SHUT_WR)
        with channel.makefile("rb") as stream:
            reply = stream.read(65537)
        if len(reply) > 65536 or not reply.startswith(b"OK\n"):
            return 1
        sys.stdout.buffer.write(reply[3:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
