"""Trial only. The old save-conflict test again and again in one installation, with the order of what happened."""

import json

import test_trial_conflict_order as old
from test_card25_records import OUT_DIR, fresh_install, pytestmark  # noqa: F401


def test_repeat(monkeypatch, tmp_path):
    body = old.test_save_conflict.__closure__[0].cell_contents
    with fresh_install(monkeypatch, tmp_path, OUT_DIR / "repeat") as a:
        every = []
        for n in range(8):
            try:
                body(a)
            except AssertionError:
                pass
            every.append({"trouble": a.seen.pop("trouble", None), "orders": {k: a.seen[k].get("order") for k in list(a.seen) if k.endswith(" notes")}})
            for k in list(a.seen):
                if "mouse" in k or "keyboard" in k:
                    del a.seen[k]
            (OUT_DIR / "repeat" / "every.json").write_text(json.dumps(every, ensure_ascii=False, indent=1))
