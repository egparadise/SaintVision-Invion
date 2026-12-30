"""Lifetime of a loopback Vite server owned by a browser verifier."""
from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path


def start_vite(web: Path, port: int, *, preview: bool = False, env: dict[str, str] | None = None) -> subprocess.Popen:
    # Run the dev lifecycle hook before starting Node directly. Its PID then
    # identifies the server, rather than a transient npm.cmd shell.
    if not preview:
        npm = "npm.cmd" if os.name == "nt" else "npm"
        subprocess.run([npm, "run", "predev"], cwd=web, env=env, check=True)
    command = ["node", "node_modules/vite/bin/vite.js"]
    if preview:
        command.append("preview")
    command.extend(["--host", "127.0.0.1", "--port", str(port), "--strictPort"])
    return subprocess.Popen(command, cwd=web, env=env, start_new_session=os.name == "posix")


def stop_vite(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        result = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        if result.returncode and process.poll() is None:
            raise RuntimeError(f"Could not stop owned Vite tree {process.pid}: taskkill {result.returncode}")
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            raise
        process.wait(timeout=5)
