#!/usr/bin/env bash
# Hosted Linux only. No global install, package hooks, login or model traffic.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "$(uname -sm)" == "Linux x86_64" ]]
umask 022
stage=$(mktemp -d /tmp/real-cli.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
chmod 755 "$stage"
mkdir "$stage"/{bin,tests,src}
cp pyproject.toml "$stage/"
cp tests/test_cli_adapters.py "$stage/tests/"
mkdir -p "$stage/src/saintvision/adapters"
cp src/saintvision/{__init__,ids}.py "$stage/src/saintvision/"
cp src/saintvision/adapters/{__init__,agents,cli,contract,process_output,reference}.py "$stage/src/saintvision/adapters/"
python=$(command -v python)
node=$(command -v node)
ln -s "$node" "$stage/bin/node"
report="$PWD/real-cli.xml"
cd "$stage"

fetch() {
    curl --fail --silent --show-error --location --proto '=https' --retry 3 \
        --max-time 300 --output "$1" "$2"
    printf '%s  %s\n' "$3" "$1" | sha256sum --check -
}

# SHA-256 sources, in download order:
# https://downloads.claude.ai/claude-code-releases/2.1.358/manifest.json (platforms.linux-x64.checksum)
# https://api.github.com/repos/openai/codex/releases/tags/rust-v0.180.0 (asset digest)
# https://api.github.com/repos/google-gemini/gemini-cli/releases/tags/v0.74.1 (asset digest)
# https://us-central1-apt.pkg.dev/projects/antigravity-auto-updater-dev/dists/antigravity-debian/main/binary-amd64/Packages (Version and SHA256)
fetch bin/claude https://downloads.claude.ai/claude-code-releases/2.1.358/linux-x64/claude \
    b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5
fetch codex.tar.gz https://github.com/openai/codex/releases/download/rust-v0.180.0/codex-x86_64-unknown-linux-musl.tar.gz \
    5e71d014a798f154f0bf569f7b3b580b6506ddc3981fadbe8c7947c9bb8ea008
fetch gemini.zip https://github.com/google-gemini/gemini-cli/releases/download/v0.74.1/gemini-cli-bundle.zip \
    7d3c358a993cb526c96e18d50cbea5428f192f927dd349d5af9fde592ff3771b
fetch antigravity.deb https://us-central1-apt.pkg.dev/projects/antigravity-auto-updater-dev/pool/antigravity-debian/antigravity_1.23.2-1776332190_amd64_d29aa2e214aa69c5a7199fce43624422.deb \
    bdd5f32d26791c36640bd2f713f5ebd6e78fe429c3cc27a72668fda6ad6317a4

tar -xzf codex.tar.gz codex-x86_64-unknown-linux-musl
mv codex-x86_64-unknown-linux-musl bin/codex
unzip -q gemini.zip -d gemini
chmod 755 bin/claude bin/codex gemini/gemini.js
ln -s "$stage/gemini/gemini.js" bin/gemini
test "$(dpkg-deb -f antigravity.deb Version)" = 1.23.2-1776332190
dpkg-deb -x antigravity.deb ide
ln -s "$stage/ide/usr/share/antigravity/bin/antigravity" bin/antigravity

# Run as an unprivileged uid without the runner's groups, environment,
# network or writable checkout. Only a fresh home and the report are writable.
touch real-cli.xml
sudo chown nobody:nogroup real-cli.xml
sudo unshare --net -- setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs \
    env -i PATH="$stage/bin:/usr/bin:/bin" LANG=C.UTF-8 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "$python" -B - <<'PY'
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as home:
    os.environ["HOME"] = home
    for tool, version in (("claude", "2.1.358"), ("codex", "0.180.0"),
                          ("gemini", "0.74.1"), ("antigravity", "1.23.2")):
        if shutil.which(tool) != str(Path.cwd() / "bin" / tool):
            raise SystemExit(f"{tool} missing from verified bundle")
        result = subprocess.run([tool, "--version"], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=15)
        if tool == "antigravity":
            import json
            app = Path("ide/usr/share/antigravity/resources/app")
            for meta in ("package.json", "product.json"):
                data = json.loads((app / meta).read_text())
                print(meta, {k: v for k, v in data.items() if "version" in k.lower()
                             and isinstance(v, str) and re.fullmatch(r"[0-9.]+", v)})
            print("IDE version lines", re.findall(r"(?m)^\d+\.\d+\.\d+$", result.stdout))
        if result.returncode or not re.search(r"(?<![\d.])" + re.escape(version) + r"(?![\d.])", result.stdout):
            raise SystemExit(f"{tool} version check failed (exit {result.returncode})")
        print(tool, version, flush=True)
    sys.path.insert(0, "src")
    from saintvision.adapters.agents import adapter_for
    from saintvision.adapters.cli import LoginState

    for name in ("claude-code", "codex-cli"):
        if adapter_for(name).login_state()[0] != LoginState.LOGGED_OUT:
            raise SystemExit(f"{name} did not report a signed-out session")
        print(name, "logged out", flush=True)
    print("Gemini and Antigravity: version only, no status subcommand tested", flush=True)
    # The adapter maps an unsuccessful text probe to logged out. Confirm
    # that Codex actually recognized the subcommand, too.
    status = subprocess.run(["codex", "login", "status"], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=15)
    if status.returncode != 1 or "Not logged in" not in status.stderr.splitlines():
        raise SystemExit("Unexpected Codex logged-out status")
    subprocess.run([sys.executable, "-B", "-m", "pytest", "--noconftest", "-p", "no:cacheprovider",
                    "-q", "--junitxml=real-cli.xml",
                    "tests/test_cli_adapters.py::test_the_tool_definitions_match_what_the_tools_actually_offer"],
                   check=True)
PY

# A missing executable would normally skip a workstation test. Require
# every exact parametrized identity here before publishing its real JUnit.
"$python" - <<'PY'
import xml.etree.ElementTree as ET
cases = list(ET.parse("real-cli.xml").iter("testcase"))
expected = {f"tests.test_cli_adapters::test_the_tool_definitions_match_what_the_tools_actually_offer[{tool}]"
            for tool in ("claude-code", "codex-cli", "gemini-cli", "antigravity")}
passed = {f"{case.get('classname')}::{case.get('name')}" for case in cases
          if not any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))}
if len(cases) != len(expected) or passed != expected:
    raise SystemExit("Expected all four real CLI probes to pass")
PY
cp real-cli.xml "$report"
