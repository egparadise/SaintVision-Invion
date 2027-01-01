"""Hosted-only entry point for a single joined journey, with real application routes."""
from pathlib import Path
from uuid import uuid4
import json
import psycopg
import os
import shutil
import subprocess
import sys
import tempfile
import time

from fastapi.testclient import TestClient

from five_fleet_joined_departure import ORDERS, ROOT, read, run
from five_fleet_regular_cycle import publish_json
from five_fleet_replacement_sequence import voters
from five_fleet_replacement_restore import signing_key
from five_fleet_workload import database
from five_fleet_workload_setup import provision
from fixed_renewal_interruptions import Scenario
from inv.app import create_app
from jwt_support import jwt_fixture
from node_transition_approval import TRUST
from saintvision.ids import new_id


def operators(request, directory, issuer):
    tenant = request["tenant"]
    config = directory / "api.json"
    publish_json(config, dict(business=True, identity=dict(tenant_id=tenant, issuer=issuer)))
    env = dict(os.environ, INV_PROVISION_DSN=request["database"]["dsn"], INV_API_CONFIG=str(config))

    def cli(tool, *args):
        result = subprocess.run([sys.executable, ROOT / "tools" / tool, "--tenant", tenant, *args],
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert result.returncode == 0, "synthetic operator setup refused"
        return json.loads(result.stdout)

    for actor in ("requester", "approver1", "approver2"):
        user = new_id("user")
        info = cli("provision_account.py", "--user", user, "--issuer", issuer, "--sub", actor,
                   "--account-only", "--apply", "--reason", "Disposable joined journey")
        assert info["linked"] is True
        grants = ("can_resume", "can_contain") if actor == "requester" else ("can_approve",)
        for i, grant in enumerate(grants):
            params = ["provision_operator_grants.py", "--user-id", user, "--grant", grant]
            if not i:
                params.extend(("--person-id", str(uuid4())))
            confirm = cli(*params, "--check")["confirm"]
            applied = cli(*params, "--apply", "--confirm", confirm, "--reason", "Disposable joined journey")
            assert applied["applied"] is True and grant in applied["after"]


def main():
    if not (__debug__ and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0
            and not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")):
        raise RuntimeError("requires private disposable hosted runner")
    request = read(Path(os.environ["NODE_FIVE_FLEET_INPUT"]))
    order = request["extra"]["joinedOrder"]
    assert order in ORDERS and request["command"] == "five-rerenew" and request["stageIndex"] == 7
    home = Path(request["workspace"]) / "operator"
    # Validate the synthetic Postgres endpoint and container identity before any provisioning.
    Scenario(request, ORDERS[order][0], home / "batches/five-renew", home / "joined-validation")
    # Static CPU inventory is part of the existing disposable fixture. The only
    # table removed is its one-shot writer sample, never used by assignment-job.
    provision(request)
    with psycopg.connect(request["database"]["dsn"]) as db:
        assert db.execute("SELECT login FROM public.fixture_writer_sample").fetchall() == [
            ("fixture_writer_" + request["runId"],)]
        db.execute("DROP TABLE public.fixture_writer_sample RESTRICT")
    people = voters()
    for who in people[1].keys() - {people[0]}:
        shutil.copytree(TRUST / "overlap-approvers" / who, TRUST / "withdrawal-approvers" / who)
    signers = {kind: signing_key(kind) for kind in ("backup", "restore")}
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        directory = Path(tmp)
        issuer = "https://synthetic-idp.invalid/" + request["tenant"]
        operators(request, directory, issuer)
        db = database(request)
        jwt = None
        created = None

        def api(method, path, body=None, actor="requester"):
            nonlocal jwt, created
            # One real hour passes between probes. Refresh only the synthetic issuer.
            if jwt is None or time.monotonic() - created >= 3000:
                jwt = jwt_fixture(directory, request["tenant"], issuer=issuer)
                created = time.monotonic()
            headers = {"Authorization": "Bearer " + jwt.token(actor), "Idempotency-Key": uuid4().hex}
            with TestClient(create_app(db, jwt.auth), raise_server_exceptions=False) as client:
                result = client.request(method, "/v1/" + path, headers=headers, json=body)
            assert result.is_success, ("operator API refused", result.status_code)
            return result.json()

        run(request, order, people, api, signers)


if __name__ == "__main__":
    main()
