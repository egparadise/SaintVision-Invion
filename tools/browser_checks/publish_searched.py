"""Copy what a job wants to publish, but only after all of it was searched for the login secrets.

    python tools/browser_checks/publish_searched.py <folder> <values> <new folder>

``values`` is the private file of the login test: one JSON string per line, written before each value is used.
Its last line is written when the test has ended, passed or failed: how many values there are and the SHA-256 of
the lines before. Without it, or when it does not fit, a value could be missing and nothing is published.
The copies are the very bytes that were searched, so nothing written later is published unsearched. Exit 0:
every file was searched and holds nothing. Exit 1: something was found, or the search could not be finished;
then the new folder does not exist. Only file names are printed, never what was found.
"""
import base64
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import quote, quote_plus

TEXT = {".json", ".jsonl", ".xml", ".txt", ".log", ".md"}  # anything else could hide a value, such as an archive
PIECE = 16  # a message that is cut short still holds a piece of this length
PATTERNS = {
    "a token": re.compile(rb"eyJ[\w-]{8,}\."),
    "a private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY"),
    "a login code": re.compile(rb"(?i)[?&#](?:code|session_code|session_state|id_token_hint|code_verifier)=[\w.%-]{16,}"),
}


def forms(value: str) -> set[bytes]:
    raw = value.encode()
    found = {raw, quote(value, safe="").encode(), quote_plus(value).encode(), html.escape(value).encode(),
             json.dumps(value)[1:-1].encode()}
    for before in range(3):  # base64 of a longer text that holds the value, such as "name:password"
        text = base64.b64encode(bytes(before) + raw)
        inner = text[4 if before else 0:len(raw + bytes(before)) // 3 * 4]
        found |= {inner, inner.replace(b"+", b"-").replace(b"/", b"_")} if len(inner) >= 8 else set()
    return found


def found_in(content: bytes, values: list[str]) -> str | None:
    """What kind of secret the content holds, without saying which."""
    for kind, pattern in PATTERNS.items():
        if pattern.search(content):
            return kind
    if any(form in content for value in values for form in forms(value)):
        return "a login value"
    pieces = {raw[at:at + PIECE] for raw in (value.encode() for value in values) for at in range(len(raw) - PIECE + 1)}
    if pieces and any(content[at:at + PIECE] in pieces for at in range(len(content) - PIECE + 1)):
        return "a part of a login value"
    return None


class Incomplete(ValueError):
    """The list of values does not say that it is whole."""


def complete(content: bytes) -> list[str]:
    *lines, last = content.splitlines(keepends=True) or [b""]
    try:
        values, end = [json.loads(line) for line in lines], json.loads(last)
    except ValueError:
        raise Incomplete from None
    if not last.endswith(b"\n") or end != {"values": len(values), "sha256": hashlib.sha256(b"".join(lines)).hexdigest()}:
        raise Incomplete
    return values


def search(folder: Path, values_file: Path) -> tuple[dict[str, bytes], list[str]]:
    """The searched files, and what stands in the way of publishing them."""
    values = complete(values_file.read_bytes())
    if not all(isinstance(value, str) and len(value) >= 8 for value in values):
        raise ValueError
    files, trouble = {}, []
    for number, path in enumerate(sorted(folder.rglob("*")), 1):
        name = path.relative_to(folder).as_posix()
        if found_in(name.encode(), values):
            trouble.append(f"file number {number}: its name holds a secret")
        elif path.is_symlink() or not (path.is_dir() or path.is_file()):
            trouble.append(f"{name}: not an ordinary file")
        elif path.is_file():
            files[name] = path.read_bytes()
            if path.suffix not in TEXT:
                trouble.append(f"{name}: this kind of file cannot be searched")
            elif kind := found_in(files[name], values):
                trouble.append(f"{name}: holds {kind}")
    if not files:
        trouble.append("there is no file to search")
    return files, trouble


def main(folder: str, values_file: str, target: str) -> int:
    out = Path(target)
    try:
        files, trouble = search(Path(folder), Path(values_file))
        if not trouble:
            out.mkdir()
            for name, content in files.items():
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                (out / name).write_bytes(content)
    except Exception as exc:  # its text could hold a value
        trouble = [f"the search was not finished: {type(exc).__name__}"]
        shutil.rmtree(out, ignore_errors=True)
    for line in trouble:
        print("not published:", line)
    if not trouble:
        print(f"searched {len(files)} files, nothing found")
    return 1 if trouble else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
