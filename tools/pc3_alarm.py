"""Local systemd timer entry point. Never emit subjects, credentials or raw details."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import UUID

from tools import alarm_check


def main():
    try:
        root = Path(os.environ["CREDENTIALS_DIRECTORY"])
        dsn = (root / "dsn").read_text().strip()
        tenant = str(UUID((root / "tenant").read_text().strip()))
        report = alarm_check.evaluate(dsn, tenant, datetime.now(timezone.utc), kernel_only=True)
        daily = [row for row in report["alarms"] if row.get("detail") == "daily-business-check"]
        measured = [row for row in report["alarms"] if row not in daily]
        print(json.dumps({
            "evaluatedAt": report["evaluatedAt"].isoformat(),
            "alarms": [{key: row[key] for key in ("alarm", "severity", "status")}
                       for row in measured],
            "dailyNotEvaluated": [row["alarm"] for row in daily],
            "notEvaluable": len(report["notEvaluable"]),
            "governanceGated": len(report["governanceGated"]),
        }, ensure_ascii=False))
        return alarm_check.exit_code({
            "unknown": [row for row in measured if row["status"] == "unknown"],
            "firing": [row for row in measured if row["status"] == "firing"],
        })
    except Exception:
        print('{"status":"unknown"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
