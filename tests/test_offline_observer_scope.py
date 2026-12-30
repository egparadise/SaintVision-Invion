"""The offline product path must not depend on a running legacy plain node."""
import ast
from pathlib import Path


def test_offline_transition_never_dispatches_plain_observer():
    root = Path(__file__).resolve().parents[1]
    fixed = root / "tools/node_fixed_host.py"
    plain = root / "tools/node_plain_floor.py"
    fixed_calls = []
    for directory in (root / "tools", root / "deploy/lan"):
        for path in directory.rglob("*"):
            if path.suffix not in {".py", ".sh", ".ps1"} or path == plain:
                continue
            source = path.read_text(encoding="utf-8-sig")
            assert "node_plain_floor" not in source, path
            if "--observe-peer-policy-floor" not in source:
                continue
            assert path == fixed, path
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.List):
                    tokens = [arg.value for arg in node.elts if isinstance(arg, ast.Constant)]
                    if "--observe-peer-policy-floor" in tokens:
                        assert "--fixed-layout-generation" in tokens
                        fixed_calls.append(path)
    assert fixed_calls == [fixed]
