"""The application rights of the transition operator, from the guide a DBA follows."""
from pathlib import Path
import re

GUIDE = Path(__file__).resolve().parents[1] / "deploy/lan/transition/SUCCESSION.md"


def _block(title, role):
    assert re.fullmatch(r"[a-z_][a-z0-9_]*", role)
    text = GUIDE.read_text(encoding="utf-8")
    block, = re.findall(rf"^```sql\n-- transition operator {title}\n(.*?)^```$", text, re.S | re.M)
    return text, block


def operator_check(role):
    """The query that reads the rights back, and the rows it must print."""
    text, block = _block("check", role)
    expected, = re.findall(r"^```text\n(execution_deliveries\|.*?)^```$", text, re.S | re.M)
    return block.replace(":'operator'", f"'{role}'"), [tuple(row.split("|")) for row in expected.splitlines()]


def operator_rights(role):
    _, block = _block("rights", role)
    statements = [line.removesuffix(";").replace(':"operator"', f'"{role}"') for line in block.splitlines()]
    assert statements and all(line.startswith("GRANT ") and f'"{role}"' in line for line in statements)
    return statements
