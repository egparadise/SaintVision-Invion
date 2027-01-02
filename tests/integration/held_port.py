"""Choose a free port that stays ours until a server started later binds it."""
import os
import socket

_held = []


def hold_port(address="127.0.0.1"):
    """The socket stays bound and never listens, so outgoing connections and other free-port choices skip the port.

    On Linux a server that sets SO_REUSEADDR can still bind it, and a connection while no server runs is refused.
    Windows has no such sharing, so there the port is released as before.
    """
    held = socket.socket()
    if os.name != "nt":
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind((address, 0))
    port = held.getsockname()[1]
    if os.name == "nt":
        held.close()
    else:
        _held.append(held)
    return port
