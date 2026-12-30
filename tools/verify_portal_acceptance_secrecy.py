"""Check that the acceptance tool never exports the credential, using a mock IdP's synthetic tokens.

Runs ``tools/verify_portal_login_acceptance.py`` as a separate process against
the mock site of ``tools/verify_portal_idp_csp_browser.py`` (short token
lifetime), once per case:

* ``success``: the whole flow passes;
* ``failure``: ``/v1/session`` rejects every token; the tool must fail;
* ``timeout``: the token endpoint stalls and the tool raises a timeout;
* ``secret-exception``: the tool is started through a wrapper whose API call waits 5 s (so the
  open browser profile is sampled) and raises an exception whose message holds the real access
  token, a truncated copy, its payload segment and a URL-encoded copy; only the fixed error
  name may come out;
* ``logout-error``: the IdP answers end-session with 400; the logout check must fail;
* ``logout-stalled``: the IdP shows a logout confirmation page that never returns; the
  logout check must fail.

The mock IdP lives in this process, so every authorization code and token it
issues is known here and only here. A value counts as found when any 16
consecutive characters of it appear, in plain, standard-base64 or
percent-encoded form, as ASCII/UTF-8 or UTF-16 (``SecretIndex`` of the
acceptance tool). Truncated tokens, single JWT segments and tokens with an
altered signature are therefore found too.

Where it looks:

* while each case runs, repeatedly: the command line of every process on the
  machine (CIM ``Win32_Process``; ``/proc`` elsewhere, about every 2-3 s), which
  covers the tool, the Playwright driver and every browser process; and, every
  0.5 s in a separate thread, every file in the tool's own temp folder (``TEMP``/``TMP`` point there, so the browser profile and
  Playwright artefacts land in it) and in the output folder, read while the
  browser is still open. Folders are always descended; only files are filtered
  by modification time;
* after each case: the tool's stdout/stderr, its receipt, the shell history
  files and (Windows) the clipboard;
* after all cases: every file modified since the first case under the whole
  system temp folder, without pruning folders by modification time.

Positive controls must be found, otherwise the scan is reported blind: a
40-character middle fragment of a synthetic token written as UTF-16LE in a
folder whose parent existed before the run (and whose modification time is set
back), a 24-character prefix on a short-lived process's command line, and one
more planted file for the system temp walk.

Limits: processes that live shorter than one sample (about 2-3 s), fragments
shorter than 16 characters, and other encodings (hex, base64 of the token) are
not covered. Environment variables of other processes are not readable without
extra modules; the tool reports its own argv and environment check, and this
harness gives it an environment with no credential.

Findings are reported as locations and counts; the secret values are never
written anywhere.

Usage:
    python tools/verify_portal_acceptance_secrecy.py --dist apps/web/dist --output <report.json>
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import verify_portal_idp_csp_browser as mock  # noqa: E402
from tools import verify_portal_login_acceptance as acceptance  # noqa: E402

SecretIndex = acceptance.SecretIndex
TOOL = ROOT / "tools/verify_portal_login_acceptance.py"
MAX_FILE_BYTES = 32 * 1024 * 1024
CONTROL_SECRET = ("eyJhbGciOiJSUzI1NiIsImtpZCI6ImNvbnRyb2wifQ.eyJjb250cm9sIjoic3ludGhldGljLXBvc2l0aXZlIn0"
                  ".c3ludGhldGljLWNvbnRyb2wtc2lnbmF0dXJlLXZhbHVl")
JWT_SHAPE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}")
DEBUG_NAMES = {"DEBUG", "NODE_DEBUG", "DEBUG_FILE", "PWDEBUG"}

# Starts the tool with an API call that raises an exception carrying the token in several forms.
SECRET_EXCEPTION_WRAPPER = r"""
import sys, time, urllib.parse
sys.path.insert(0, sys.argv[1])
from tools import verify_portal_login_acceptance as tool
def leaky_session(self, token):
    time.sleep(5)
    raise RuntimeError("upstream refused Authorization: Bearer " + token + " | head " + token[:40]
                       + " | payload " + token.split(".")[1] + " | url " + urllib.parse.quote("?code=" + token))
tool.Api.session = leaky_session
sys.argv = [sys.argv[0]] + sys.argv[2:]
raise SystemExit(tool.main(sys.argv[1:]))
"""


def history_files() -> list[Path]:
    home = Path.home()
    out = [home / ".bash_history", home / ".zsh_history"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        out.append(Path(appdata) / "Microsoft/Windows/PowerShell/PSReadLine/ConsoleHost_history.txt")
    return [p for p in out if p.is_file()]


def command_lines() -> list[str]:
    if os.name == "nt":
        ps = "Get-CimInstance Win32_Process | ForEach-Object { if ($_.CommandLine) { $_.CommandLine } }"
        return subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60).stdout.splitlines()
    lines = []
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            lines.append(proc.read_bytes().replace(b"\0", b" ").decode(errors="replace"))
        except OSError:
            pass
    return lines


def clipboard_text() -> str | None:
    if os.name != "nt":
        return None
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=30)
    return proc.stdout


def walk_files(root: Path, skip: list[Path], since: float) -> list[Path]:
    """Files under ``root`` modified at or after ``since``; every folder is descended whatever its own mtime."""
    out: list[Path] = []
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            if path in skip:
                continue
            try:
                if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_mtime >= since - 1 and info.st_size <= MAX_FILE_BYTES:
                    out.append(path)
            except OSError:
                continue
    return out


class Watcher(threading.Thread):
    """Samples process command lines and files in the given roots for known secrets."""

    def __init__(self, secrets_source, roots: list[tuple[Path, list[Path]]], since: float):
        super().__init__(daemon=True)
        self.secrets_source, self.roots, self.since = secrets_source, roots, since
        self.stop_event = threading.Event()
        self.findings: list[dict] = []
        self.samples = 0
        self.file_samples = 0
        self.lock = threading.Lock()
        self.files_read: set[str] = set()
        self.files_unreadable: set[str] = set()
        self.control: SecretIndex | None = None
        self.control_hits = {"file": False, "commandLine": False}

    def _index(self) -> SecretIndex:
        return SecretIndex(list(self.secrets_source()))

    def _check(self, where: str, data: bytes, index: SecretIndex) -> None:
        control = self.control
        if control is not None and control.found_in_bytes(data):
            self.control_hits["commandLine" if where.startswith("process") else "file"] = True
        if index.found_in_bytes(data):
            with self.lock:
                self.findings.append({"where": where})

    def _files(self) -> list[Path]:
        out: list[Path] = []
        for root, skip in self.roots:
            out += walk_files(root, skip, self.since)
        return out

    def scan_command_lines(self) -> None:
        index = self._index()
        if not index and self.control is None:
            return
        self.samples += 1
        for line in command_lines():
            self._check(f"process command line (sample {self.samples})", line.encode("utf-8", "replace"), index)

    def scan_files(self) -> None:
        index = self._index()
        if not index and self.control is None:
            return
        self.file_samples += 1
        for path in self._files():
            try:
                data = path.read_bytes()
            except OSError:
                with self.lock:
                    self.files_unreadable.add(str(path))
                continue
            with self.lock:
                self.files_read.add(str(path))
            self._check(f"file {path}", data, index)

    def scan_once(self) -> None:
        self.scan_command_lines()
        self.scan_files()

    def run(self) -> None:
        def files_loop() -> None:
            while not self.stop_event.is_set():
                self.scan_files()
                self.stop_event.wait(0.5)
        files = threading.Thread(target=files_loop, daemon=True)
        files.start()
        while not self.stop_event.is_set():
            self.scan_command_lines()
            self.stop_event.wait(1.0)
        files.join(timeout=120)


def set_back(path: Path, seconds: float = 3600) -> None:
    past = time.time() - seconds
    os.utime(path, (past, past))


def positive_controls(watcher: Watcher, tool_temp: Path) -> dict:
    """A UTF-16LE middle fragment in a pre-existing nested folder and a prefix on a process command line."""
    watcher.control = SecretIndex([CONTROL_SECRET])
    outer = tool_temp / "existing-before-run"
    inner = outer / "nested"
    inner.mkdir(parents=True, exist_ok=True)
    control_file = inner / "control.bin"
    control_file.write_bytes(("prefix " + CONTROL_SECRET[7:47] + " suffix").encode("utf-16-le"))
    set_back(inner)
    set_back(outer)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)", "Bearer " + CONTROL_SECRET[:24]])
    try:
        time.sleep(1.5)
        watcher.scan_once()
    finally:
        proc.kill()
        proc.wait()
        control_file.unlink()
        watcher.control = None
    return dict(watcher.control_hits)


def run_case(name: str, dist: Path, out_dir: Path, token_ttl: int, issued: list[str], *,
             reject_sessions: bool = False, token_delay: float = 0.0, login_timeout: int = 60,
             logout_mode: str = "redirect", secret_exception: bool = False) -> dict:
    site = mock.MockSite("cutover", dist, token_ttl=token_ttl, reject_sessions=reject_sessions,
                         token_delay=token_delay, logout_mode=logout_mode)
    tool_temp = Path(tempfile.mkdtemp(prefix="portal-acceptance-tmp-"))
    started = time.time()
    watcher = Watcher(lambda: site.idp.issued_secrets, [(tool_temp, []), (out_dir, [])], since=started)
    receipt = out_dir / f"{name}-acceptance.json"
    tool_args = ["--portal", site.portal_origin,
                 "--receipt", str(site.rendered_dir / "portal-idp-config.receipt.json"), "--output", str(receipt),
                 "--headless", "--allow-http-loopback-portal", "--login-timeout", str(login_timeout),
                 "--logout-timeout", "10", "--expiry-grace", "15",
                 *[f"--chromium-arg={a}" for a in site.launch_args]]
    argv = ([sys.executable, "-c", SECRET_EXCEPTION_WRAPPER, str(ROOT), *tool_args] if secret_exception
            else [sys.executable, str(TOOL), *tool_args])
    env = {k: v for k, v in os.environ.items() if k.upper() not in DEBUG_NAMES}
    env.update(PYTHONUTF8="1", TEMP=str(tool_temp), TMP=str(tool_temp), TMPDIR=str(tool_temp))
    try:
        controls = positive_controls(watcher, tool_temp)
        watcher.start()
        proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600)
        watcher.stop_event.set()
        watcher.join(timeout=120)
        watcher.scan_once()
        secrets = [s for s in site.idp.issued_secrets if len(s) >= acceptance.WINDOW]
        issued += secrets
        index = SecretIndex(secrets)
        after = {"stdout": proc.stdout, "stderr": proc.stderr,
                 "receipt": receipt.read_text(encoding="utf-8") if receipt.exists() else ""}
        for path in history_files():
            after[f"history {path.name}"] = path.read_text(encoding="utf-8", errors="replace")
        clip = clipboard_text()
        if clip is not None:
            after["clipboard"] = clip
        after_hits = [where for where, text in after.items() if index.found_in(text)]
        jwt_shaped = [where for where in ("stdout", "stderr", "receipt") if JWT_SHAPE.search(after[where])]
        (out_dir / f"{name}-tool.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
        tool_result = json.loads(after["receipt"]) if after["receipt"] else {}
        return {
            "case": name,
            "rejectSessions": reject_sessions,
            "tokenDelaySeconds": token_delay,
            "logoutMode": logout_mode,
            "secretException": secret_exception,
            "toolExit": proc.returncode,
            "toolStatus": tool_result.get("status"),
            "toolChecks": tool_result.get("checks"),
            "toolError": tool_result.get("error"),
            "toolLogoutStep": (tool_result.get("steps") or {}).get("logout"),
            "toolBoundary": tool_result.get("boundary"),
            "secretsIssued": len(secrets),
            "commandLineSamples": watcher.samples,
            "fileSamples": watcher.file_samples,
            "filesRead": len(watcher.files_read),
            "filesUnreadable": len(watcher.files_unreadable),
            "browserProfileFilesRead": sum(1 for f in watcher.files_read if "playwright" in f.lower()),
            "findingsDuringRun": watcher.findings,
            "findingsAfterRun": after_hits,
            "jwtShapedTextInOutputs": jwt_shaped,
            "clipboardChecked": clip is not None,
            "positiveControlsDetected": controls,
        }
    finally:
        site.close()
        shutil.rmtree(tool_temp, ignore_errors=True)


def system_temp_after(issued: list[str], since: float, out_dir: Path) -> dict:
    """Every file modified since ``since`` under the system temp folder, plus a planted control."""
    temp_root = Path(tempfile.gettempdir())
    index = SecretIndex(issued)
    control = SecretIndex([CONTROL_SECRET])
    outer = Path(tempfile.mkdtemp(prefix="portal-secrecy-control-"))
    inner = outer / "nested"
    inner.mkdir()
    (inner / "control.txt").write_text("x " + CONTROL_SECRET[30:70] + " y", encoding="utf-8")
    set_back(inner)
    set_back(outer)
    # The agent worktree folder under temp is skipped; the output folder is scanned on its own.
    skip = [temp_root / "claude"]
    findings, control_found, checked, unreadable = [], False, 0, 0
    try:
        for root, root_skip in ((temp_root, skip), (out_dir, [])):
            for path in walk_files(root, root_skip, since):
                try:
                    data = path.read_bytes()
                except OSError:
                    unreadable += 1
                    continue
                checked += 1
                control_found = control_found or control.found_in_bytes(data)
                if index.found_in_bytes(data):
                    findings.append({"where": f"file {path}"})
    finally:
        shutil.rmtree(outer, ignore_errors=True)
    return {"filesChecked": checked, "filesUnreadable": unreadable, "findings": findings,
            "controlFound": control_found}


def provenance() -> dict:
    def git(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return {"sourceRevision": git("rev-parse", "HEAD"), "cleanCheckout": git("status", "--porcelain") == ""}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dist", type=Path, default=ROOT / "apps/web/dist")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--token-ttl", type=int, default=20)
    args = parser.parse_args(argv)
    out_dir = args.output.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    first_started = time.time()
    issued: list[str] = []
    ttl = args.token_ttl
    cases = {c["case"]: c for c in [
        run_case("success", args.dist, out_dir, ttl, issued),
        run_case("failure", args.dist, out_dir, ttl, issued, reject_sessions=True),
        run_case("timeout", args.dist, out_dir, ttl, issued, token_delay=25, login_timeout=8),
        run_case("secret-exception", args.dist, out_dir, ttl, issued, secret_exception=True),
        run_case("logout-error", args.dist, out_dir, ttl, issued, logout_mode="error"),
        run_case("logout-stalled", args.dist, out_dir, ttl, issued, logout_mode="confirm"),
    ]}
    system_temp = system_temp_after(issued, first_started, out_dir)
    issued.clear()
    c = cases

    def failed(case: dict) -> bool:
        return case["toolExit"] == 1 and case["toolStatus"] == "FAIL"

    def logout_failed_after_login(case: dict, idp_status: int) -> bool:
        checks, step = case["toolChecks"] or {}, case["toolLogoutStep"] or {}
        return (failed(case) and case["toolError"] is None and checks.get("login") is True
                and checks.get("logout") is False and step.get("idpLogoutStatus") == idp_status
                and step.get("backAtPortalLogin") is False)

    checks = {
        "successPathPassed": c["success"]["toolExit"] == 0 and c["success"]["toolStatus"] == "PASS",
        "failurePathFailedClosed": failed(c["failure"]) and c["failure"]["toolError"] is None
        and (c["failure"]["toolChecks"] or {}).get("login") is False,
        "timeoutReportedByFixedName": failed(c["timeout"])
        and c["timeout"]["toolError"] == {"name": "timeout", "stage": "login"},
        "secretExceptionReportedByFixedName": failed(c["secret-exception"])
        and c["secret-exception"]["toolError"] == {"name": "internal-error", "stage": "login"}
        and c["secret-exception"]["secretsIssued"] >= 3,
        "logoutErrorFailsClosed": logout_failed_after_login(c["logout-error"], 400),
        "logoutStalledFailsClosed": logout_failed_after_login(c["logout-stalled"], 200),
        "noCredentialInCommandLinesOrFiles": all(not x["findingsDuringRun"] for x in c.values()),
        "noCredentialInOutputsHistoryOrClipboard": all(not x["findingsAfterRun"] and not x["jwtShapedTextInOutputs"]
                                                       for x in c.values()),
        "noCredentialInSystemTemp": not system_temp["findings"],
        "toolSelfCheckArgvAndEnv": all((x["toolBoundary"] or {}).get("argvHasNoCredential") is True
                                       and (x["toolBoundary"] or {}).get("environmentHasNoCredential") is True
                                       for x in c.values()),
        "scannerNotBlind": all(all(x["positiveControlsDetected"].values()) for x in c.values())
        and system_temp["controlFound"],
        "browserProfileWasScanned": all(x["browserProfileFilesRead"] > 0 for x in c.values()),
    }
    report = {"status": "PASS" if all(checks.values()) else "FAIL", "checks": checks, "cases": list(c.values()),
              "systemTempAfterAllCases": system_temp, "mockContractOnly": True, **provenance(),
              "generatedAtUtc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "checks": checks}, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
