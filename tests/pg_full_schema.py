"""Install the product migration history into an explicitly named disposable database."""
import os
from pathlib import Path
import subprocess
import sys

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import URL


def migrate(dsn, direction, revision):
    detail = conninfo_to_dict(dsn)
    root = Path(__file__).resolve().parents[1]
    url = URL.create("postgresql+psycopg", username=detail.get("user"), password=detail.get("password"),
                     host=detail.get("host"), port=int(detail.get("port", 5432)), database=detail["dbname"])
    env = dict(os.environ, INV_MIGRATION_DSN=url.render_as_string(hide_password=False))
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(root/"alembic.ini"), direction, revision],
                   cwd=root, env=env, check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)


def upgrade(dsn, revision="head"):
    migrate(dsn, "upgrade", revision)
