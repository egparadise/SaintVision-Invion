"""Check that the acceptance tool never exports the credential, using a mock IdP's synthetic tokens.

Runs ``tools/verify_portal_login_acceptance.py`` as a separate process against
the mock site of ``tools/verify_portal_idp_csp_browser.py`` (short token
lifetime) three times: the success path, ``/v1/session`` rejecting every token
(fail-closed path), and a stalled token endpoint that makes the tool raise
(error-message path). The mock IdP lives in this process, so
every authorization code and token it issues is known here and only here.

While each run is in progress this harness repeatedly looks for those values in:

* the command line of every process on the machine (CIM ``Win32_Process``;
  ``/proc`` elsewhere), which covers the tool, the Playwright driver and every
  browser process;
* every file created or modified since the run started under the system temp
  folder (browser profile, Playwright artefacts) and the output folder, read
  while the browser is still open.

After each run it also checks the tool's stdout/stderr, its receipt and the
shell history files. Positive controls plant one synthetic token in a temp
file and in a short-lived process's command line, and must be found; otherwise
the scan is reported blind. Environment variables of other processes are not
readable without extra modules; the tool reports its own environment and argv
check, and this harness passes it an environment with no credential.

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
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import verify_portal_idp_csp_browser as mock  # noqa: E402

TOOL = ROOT / "tools/verify_portal_login_acceptance.py"
MAX_FILE_BYTES = 32 * 1024 * 1024


def history_files() -> list[Path]:
    home = Path.home()
    out = [home / ".bash_history", home / ".zsh_history"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        out.append(Path(appdata) / "Microsoft/Windows/PowerShell/PSReadLine/ConsoleHost_history.txt")
    return [p for p in out if p.is_file()]


def command_lines() -> list[str]:
    if os.name == "nt":
        ps = ("Get-CimInstance Win32_Process | ForEach-Object { if ($_.CommandLine) { $_.CommandLine } }")
        return subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60).stdout.splitlines()
    lines = []
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            lines.append(proc.read_bytes().replace(b"\0", b" ").decode(errors="replace"))
        except OSError:
            pass
    return lines


class Watcher(threading.Thread):
    """Samples process command lines and recently written files for known secrets."""

    def __init__(self, secrets_source, roots: list[tuple[Path, list[Path]]], since: float):
        super().__init__(daemon=True)
        self.secrets_source, self.roots, self.since = secrets_source, roots, since
        self.stop_event = threading.Event()
        self.findings: list[dict] = []
        self.samples = 0
        self.files_read: set[str] = set()
        self.control_secret: str | None = None
        self.control_hits = {"file": False, "commandLine": False}

    def _secrets(self) -> list[str]:
        values = [s for s in list(self.secrets_source()) if len(s) >= 8]
        if self.control_secret:
            values.append(self.control_secret)
        return values

    def _hit(self, where: str, text: str, secrets: list[str]) -> None:
        for value in secrets:
            if value in text:
                if value == self.control_secret:
                    self.control_hits["commandLine" if where.startswith("process") else "file"] = True
                else:
                    self.findings.append({"where": where})
                return

    def _files(self) -> list[Path]:
        out = []

        def walk(folder: Path, skip: list[Path]) -> None:
            try:
                entries = list(os.scandir(folder))
            except OSError:
                return
            for entry in entries:
                path = Path(entry.path)
                if path in skip:
                    continue
                try:
                    if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if entry.is_dir(follow_symlinks=False):
                        if info.st_mtime >= self.since - 1:
                            walk(path, skip)
                    elif info.st_mtime >= self.since - 1 and info.st_size <= MAX_FILE_BYTES:
                        out.append(path)
                except OSError:
                    continue

        for root, skip in self.roots:
            walk(root, skip)
        return out

    def scan_once(self) -> None:
        secrets = self._secrets()
        if not secrets:
            return
        self.samples += 1
        for i, line in enumerate(command_lines()):
            self._hit(f"process command line (sample {self.samples})", line, secrets)
        for path in self._files():
            try:
                data = path.read_bytes().decode("latin-1")
            except OSError:
                continue
            self.files_read.add(str(path))
            self._hit(f"file {path}", data, secrets)

    def run(self) -> None:
        while not self.stop_event.is_set():
            self.scan_once()
            self.stop_event.wait(2.0)


def positive_controls(watcher: Watcher, temp_root: Path) -> dict:
    watcher.control_secret = "eyJhbGciOiJSUzI1NiJ9.eyJjb250cm9sIjoic3ludGhldGljIn0.c3ludGhldGljLWNvbnRyb2wtc2ln"
    handle, name = tempfile.mkstemp(prefix="portal-secrecy-control-", dir=temp_root)
    os.close(handle)
    control_file = Path(name)
    control_file.write_text(watcher.control_secret, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)", watcher.control_secret])
    try:
        time.sleep(1.5)
        watcher.scan_once()
    finally:
        proc.kill()
        proc.wait()
        control_file.unlink()
        watcher.control_secret = None
    return dict(watcher.control_hits)


def run_case(name: str, dist: Path, out_dir: Path, token_ttl: int, reject_sessions: bool = False,
             token_delay: float = 0.0, login_timeout: int = 60) -> dict:
    site = mock.MockSite("cutover", dist, token_ttl=token_ttl, reject_sessions=reject_sessions,
                         token_delay=token_delay)
    temp_root = Path(tempfile.gettempdir())
    started = time.time()
    # The temp folder's own subfolder of agent worktrees is skipped; the output folder is scanned on its own.
    watcher = Watcher(lambda: site.idp.issued_secrets, [(temp_root, [temp_root / "claude"]), (out_dir, [])],
                      since=started)
    receipt = out_dir / f"{name}-acceptance.json"
    argv = [sys.executable, str(TOOL), "--portal", site.portal_origin,
            "--receipt", str(site.rendered_dir / "portal-idp-config.receipt.json"), "--output", str(receipt),
            "--headless", "--allow-http-loopback-portal", "--login-timeout", str(login_timeout), "--expiry-grace", "15",
            *[f"--chromium-arg={a}" for a in site.launch_args]]
    env = {k: v for k, v in os.environ.items() if k not in ("DEBUG", "PWDEBUG")}
    env["PYTHONUTF8"] = "1"
    try:
        controls = positive_controls(watcher, temp_root)
        watcher.start()
        proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600)
        watcher.stop_event.set()
        watcher.join(timeout=120)
        watcher.scan_once()
        secrets = [s for s in site.idp.issued_secrets if len(s) >= 8]
        after = {"stdout": proc.stdout, "stderr": proc.stderr,
                 "receipt": receipt.read_text(encoding="utf-8") if receipt.exists() else ""}
        for path in history_files():
            after[f"history {path.name}"] = path.read_text(encoding="utf-8", errors="replace")
        after_hits = [where for where, text in after.items() if any(s in text for s in secrets)]
        jwt_shaped = [where for where, text in after.items()
                      if where in ("stdout", "stderr", "receipt") and "eyJ" in text]
        (out_dir / f"{name}-tool.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
        tool_result = json.loads(after["receipt"]) if after["receipt"] else {}
        return {
            "case": name,
            "rejectSessions": reject_sessions,
            "tokenDelaySeconds": token_delay,
            "toolExit": proc.returncode,
            "toolStatus": tool_result.get("status"),
            "toolChecks": tool_result.get("checks"),
            "toolError": tool_result.get("error"),
            "toolBoundary": tool_result.get("boundary"),
            "secretsIssued": len(secrets),
            "commandLineAndFileSamples": watcher.samples,
            "filesRead": len(watcher.files_read),
            "browserProfileFilesRead": sum(1 for f in watcher.files_read if "playwright" in f.lower()),
            "findingsDuringRun": watcher.findings,
            "findingsAfterRun": after_hits,
            "jwtShapedTextInOutputs": jwt_shaped,
            "positiveControlsDetected": controls,
        }
    finally:
        site.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dist", type=Path, default=ROOT / "apps/web/dist")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--token-ttl", type=int, default=20)
    args = parser.parse_args(argv)
    out_dir = args.output.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    cases = [run_case("success", args.dist, out_dir, args.token_ttl),
             run_case("failure", args.dist, out_dir, args.token_ttl, reject_sessions=True),
             run_case("exception", args.dist, out_dir, args.token_ttl, token_delay=25, login_timeout=8)]
    success, failure, exception = cases
    checks = {
        "successPathPassed": success["toolExit"] == 0 and success["toolStatus"] == "PASS",
        "failurePathFailedClosed": failure["toolExit"] == 1 and failure["toolStatus"] == "FAIL",
        "exceptionPathReportedScrubbed": exception["toolExit"] == 1 and exception["toolStatus"] == "FAIL"
        and bool(exception["toolError"]),
        "noCredentialInCommandLinesOrFiles": all(not c["findingsDuringRun"] for c in cases),
        "noCredentialInOutputsOrHistory": all(not c["findingsAfterRun"] and not c["jwtShapedTextInOutputs"] for c in cases),
        "toolSelfCheckArgvAndEnv": all((c["toolBoundary"] or {}).get("argvHasNoCredential") is True
                                       and (c["toolBoundary"] or {}).get("environmentHasNoCredential") is True
                                       for c in cases),
        "scannerNotBlind": all(all(c["positiveControlsDetected"].values()) for c in cases),
        "browserProfileWasScanned": all(c["browserProfileFilesRead"] > 0 for c in cases),
    }
    report = {"status": "PASS" if all(checks.values()) else "FAIL", "checks": checks, "cases": cases,
              "mockContractOnly": True,
              "generatedAtUtc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "checks": checks}, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
