from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from threading import Barrier

import pytest

from tools.operational_evidence import write_evidence


def publish(directory, value, render=None):
    return write_evidence(
        {"value": value}, directory, "receipt",
        render_markdown=render or (lambda evidence: evidence["value"]),
    )


@pytest.mark.parametrize("partial", [False, True])
def test_second_file_failure_allows_retry(tmp_path, monkeypatch, partial):
    original_open = Path.open

    @contextmanager
    def partial_write(stream):
        with stream:
            class BrokenWriter:
                def write(self, value):
                    stream.write(value[:1])
                    raise OSError("injected failure")

            yield BrokenWriter()

    def fail_second(path, *args, **kwargs):
        if path.suffix == ".md":
            if partial:
                return partial_write(original_open(path, *args, **kwargs))
            raise OSError("injected failure")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "open", fail_second)
        with pytest.raises(OSError, match="injected failure"):
            publish(tmp_path, "first")
    assert list(tmp_path.iterdir()) == []
    json_file, markdown_file = publish(tmp_path, "retry")
    assert json_file.read_text() == '{\n  "value": "retry"\n}\n'
    assert markdown_file.read_text() == "retry"


def test_late_markdown_collision_preserves_existing_bytes(tmp_path):
    def create_competing_file(evidence):
        (tmp_path / "receipt.md").write_bytes(b"original")
        return evidence["value"]

    with pytest.raises(ValueError, match="refusing to overwrite"):
        publish(tmp_path, "new", create_competing_file)
    assert (tmp_path / "receipt.md").read_bytes() == b"original"
    assert not (tmp_path / "receipt.json").exists()


def test_simultaneous_writers_publish_one_consistent_pair(tmp_path):
    ready = Barrier(2)

    def render(evidence):
        ready.wait(timeout=10)
        return evidence["value"]

    def attempt(value):
        try:
            publish(tmp_path, value, render)
        except ValueError as error:
            assert "refusing to overwrite" in str(error)
            return None
        return value

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [value for value in pool.map(attempt, ["one", "two"]) if value]
    assert len(winners) == 1
    assert (tmp_path / "receipt.md").read_text() == winners[0]
    assert json.loads((tmp_path / "receipt.json").read_text()) == {"value": winners[0]}

@pytest.mark.parametrize("suffixes", [(".json",), (".md",), (".json", ".md")])
def test_existing_evidence_survives_retry(tmp_path, suffixes):
    original = {f"receipt{suffix}": suffix.encode() for suffix in suffixes}
    for name, content in original.items():
        (tmp_path / name).write_bytes(content)
    with pytest.raises(ValueError, match="refusing to overwrite"):
        publish(tmp_path, "new")
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == original
