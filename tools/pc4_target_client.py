#!/opt/verify/bin/python
"""Client for the private single-target broker. No Docker API access."""
import json
import os
import re
import socket
import sys


def main():
    args = sys.argv[1:]
    founding = os.environ.get("PC4_FOUNDING") == "1"
    if founding and args[:2] == ["exec", "-i"]:
        # The verifier and its DB share the same isolated loopback. No host exec.
        offset = 4 if args[2:4] == ["--env", "PGPASSWORD"] else 2
        if not re.fullmatch(r"sv-independent-restore-[0-9a-f]{32}", args[offset]):
            return 1
        program = args[offset+1]
        if program not in ("pg_dump", "pg_restore"):
            return 1
        os.execv("/usr/lib/postgresql/16/bin/" + program, args[offset+1:])
    if not founding and sys.argv[1] == "run":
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
        request = [args, os.environ.get("POSTGRES_PASSWORD")] if founding else sys.argv[1:]
        channel.sendall(json.dumps(request).encode())
        channel.shutdown(socket.SHUT_WR)
        with channel.makefile("rb") as stream:
            reply = stream.read(65537)
        if len(reply) > 65536 or not reply.startswith(b"OK\n"):
            return 1
    if founding and reply[3:].startswith(b"ABSENT:"):
        sys.stderr.buffer.write(reply[10:])
        return 1
    if founding and args[:3] == ["inspect", "--format", "{{json .NetworkSettings.Ports}}"]:
        # Translate the measured private listener to the original caller's endpoint format.
        host, port = reply[3:].decode().split("|")
        print(json.dumps({"5432/tcp": [{"HostIp": host, "HostPort": port}]}))
    else:
        sys.stdout.buffer.write(reply[3:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
