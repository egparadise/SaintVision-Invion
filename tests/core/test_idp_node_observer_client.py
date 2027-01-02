"""The node observer's Keycloak client: one confidential client, applied without touching others.

The checker judges the live snapshot; the configurator is run against a fake ``docker``/kcadm that
records every call, so the test sees exactly which objects a run changes. Synthetic values only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools import check_idp_realm_config as checker
from tests.core.test_check_idp_realm_config import _bash, matching_config

ROOT = Path(__file__).resolve().parents[2]
OBSERVER = "inv-node-observer"
ROLE = "inv-node-observer"


def observer_client():
    return {
        "clientId": OBSERVER,
        "enabled": True,
        "publicClient": False,
        "bearerOnly": False,
        "clientAuthenticatorType": "client-secret",
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "implicitFlowEnabled": False,
        "serviceAccountsEnabled": True,
        "redirectUris": [],
        "webOrigins": [],
        "attributes": {
            "access.token.header.type.rfc9068": "true",
            "access.token.lifespan": "300",
            "client_credentials.use_refresh_token": "false",
        },
        "defaultClientScopes": ["acr", "basic", "inv.api"],
        "protocolMappers": [
            {
                "name": "sv-api-audience",
                "protocolMapper": "oidc-audience-mapper",
                "config": {"included.client.audience": "sv-api", "access.token.claim": "true"},
            },
            {
                "name": "client-id",
                "protocolMapper": "oidc-hardcoded-claim-mapper",
                "config": {
                    "claim.name": "client_id",
                    "claim.value": OBSERVER,
                    "access.token.claim": "true",
                },
            },
            {
                "name": "service-role",
                "protocolMapper": "oidc-usermodel-client-role-mapper",
                "config": {
                    "usermodel.clientRoleMapping.clientId": OBSERVER,
                    "claim.name": "inv_service_roles",
                    "multivalued": "true",
                    "access.token.claim": "true",
                },
            },
        ],
        "serviceAccountClientRoles": [ROLE],
        "serviceAccountRealmRoles": ["default-roles-saintvision", "offline_access", "uma_authorization"],
    }


def config_with_observer():
    config = matching_config()
    config["clients"][OBSERVER] = observer_client()
    return config


def findings(config):
    return checker.drift(
        config,
        realm="saintvision",
        api_client="sv-api",
        portal_client="sv-portal",
        scope="inv.api",
        observer_client=OBSERVER,
        observer_role=ROLE,
    )


def test_the_observer_client_matches_the_service_token_contract():
    assert findings(config_with_observer()) == []


def test_without_the_option_the_observer_is_not_required():
    assert checker.drift(
        matching_config(),
        realm="saintvision",
        api_client="sv-api",
        portal_client="sv-portal",
        scope="inv.api",
    ) == []


def _mapper(client, name):
    return next(m for m in client["protocolMappers"] if m["name"] == name)


RELAXATIONS = [
    ("disabled", lambda c: c.update(enabled=False), "is disabled"),
    ("public", lambda c: c.update(publicClient=True), "not a confidential client"),
    ("bearer-only", lambda c: c.update(bearerOnly=True), "not a confidential client"),
    ("jwt-auth", lambda c: c.update(clientAuthenticatorType="client-jwt"), "client secret"),
    ("no-service-account", lambda c: c.update(serviceAccountsEnabled=False), "no service account"),
    ("browser-login", lambda c: c.update(standardFlowEnabled=True), "standardFlowEnabled"),
    ("password-grant", lambda c: c.update(directAccessGrantsEnabled=True), "directAccessGrantsEnabled"),
    ("implicit", lambda c: c.update(implicitFlowEnabled=True), "implicitFlowEnabled"),
    ("redirects", lambda c: c.update(redirectUris=["https://portal.example/*"]), "redirectUris"),
    ("jwt-typ", lambda c: c["attributes"].pop("access.token.header.type.rfc9068"), "RFC 9068"),
    ("lifespan-long", lambda c: c["attributes"].update({"access.token.lifespan": "3600"}),
     "lifespan is not pinned"),
    ("lifespan-unset", lambda c: c["attributes"].pop("access.token.lifespan"), "lifespan is not pinned"),
    ("refresh", lambda c: c["attributes"].update({"client_credentials.use_refresh_token": "true"}),
     "refresh tokens"),
    ("no-scope", lambda c: c.update(defaultClientScopes=["acr"]), "inv.api default scope"),
    ("roles-scope", lambda c: c["defaultClientScopes"].append("roles"), "makes aud a list"),
    ("no-audience", lambda c: _mapper(c, "sv-api-audience")["config"].update(
        {"included.client.audience": "account"}), "audience mapper"),
    ("client-id-portal", lambda c: _mapper(c, "client-id")["config"].update(
        {"claim.value": "sv-portal"}), "exactly client_id"),
    ("role-from-api", lambda c: _mapper(c, "service-role")["config"].update(
        {"usermodel.clientRoleMapping.clientId": "sv-api"}), "own client role"),
    ("role-single", lambda c: _mapper(c, "service-role")["config"].update(
        {"multivalued": "false"}), "own client role"),
    ("amr", lambda c: c["protocolMappers"].append(
        {"name": "amr", "protocolMapper": "oidc-amr-mapper", "config": {}}), "person-login"),
    ("extra-role", lambda c: c.update(serviceAccountClientRoles=[ROLE, "inv-node-writer"]),
     "not exactly"),
    ("no-role", lambda c: c.update(serviceAccountClientRoles=[]), "not exactly"),
    ("realm-admin", lambda c: c["serviceAccountRealmRoles"].append("admin"), "beyond the defaults"),
]


@pytest.mark.parametrize("mutate, expected", [r[1:] for r in RELAXATIONS], ids=[r[0] for r in RELAXATIONS])
def test_each_relaxation_of_the_observer_client_is_reported(mutate, expected):
    config = config_with_observer()
    mutate(config["clients"][OBSERVER])
    result = findings(config)
    assert result and all(OBSERVER in line for line in result)
    assert any(expected in line for line in result), result


def test_the_observer_cannot_be_the_portal_or_api_client():
    for name in ("sv-portal", "sv-api"):
        with pytest.raises(checker.ConfigUnusable, match="its own client"):
            checker.drift(
                matching_config(),
                realm="saintvision",
                api_client="sv-api",
                portal_client="sv-portal",
                scope="inv.api",
                observer_client=name,
            )


def test_a_snapshot_without_the_service_account_roles_is_unusable():
    config = config_with_observer()
    del config["clients"][OBSERVER]["serviceAccountClientRoles"]
    with pytest.raises(checker.ConfigUnusable, match="serviceAccountClientRoles"):
        findings(config)


def test_the_cli_judges_the_observer_only_when_asked(tmp_path, capsys):
    path = tmp_path / "realm.json"
    path.write_text(json.dumps(config_with_observer()), encoding="utf-8")
    assert checker.main(["--config", str(path), "--observer-client", OBSERVER]) == 0
    assert json.loads(capsys.readouterr().out)["observerClient"] == OBSERVER
    broken = config_with_observer()
    broken["clients"][OBSERVER]["publicClient"] = True
    path.write_text(json.dumps(broken), encoding="utf-8")
    assert checker.main(["--config", str(path)]) == 0  # not asked: not judged
    assert checker.main(["--config", str(path), "--observer-client", OBSERVER]) == 1


# --- the configurator, against a recording fake ---------------------------------------------

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
with open(os.environ["SV_FAKE_DOCKER_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args, separators=(",", ":")) + "\n")
state_path = os.environ["SV_FAKE_STATE"]
state = json.load(open(state_path)) if os.path.exists(state_path) else {
    "observer": False, "role": False, "mappers": [], "rolesScope": True, "invScope": False}

def save():
    json.dump(state, open(state_path, "w"))

if args[:2] == ["exec", "sv-idp"] and args[2:4] == ["sh", "-c"]:
    raise SystemExit(0)
if not args or args[0] != "exec":
    raise SystemExit(0)
at = 1 + (args[1] == "-i")
at += 2
method = args[at]
path = args[at + 1] if at + 1 < len(args) and not args[at + 1].startswith("-") else ""
joined = " ".join(args)
stdin = sys.stdin.read() if args[1] == "-i" else ""
observer = os.environ.get("SV_IDP_OBSERVER_CLIENT", "-")
out = None
if method == "get" and path == "realms/saintvision":
    out = {"realm": "saintvision", "enabled": True, "accessTokenLifespan": 300, "sslRequired": "external"}
elif method == "get" and path == "clients" and "clientId=sv-api" in joined:
    print("api-id")
elif method == "get" and path == "clients" and "clientId=sv-portal" in joined:
    print("portal-id")
elif method == "get" and path == "clients" and "clientId=" + observer in joined:
    if state["observer"]:
        print("observer-id")
elif method == "create" and path == "clients" and "clientId=" + observer in joined:
    state["observer"] = True
elif method == "get" and path == "clients/api-id":
    out = {"clientId": "sv-api"}
elif method == "get" and path == "clients/portal-id":
    out = {"clientId": "sv-portal"}
elif method == "get" and path == "clients/observer-id":
    out = {"clientId": observer}
elif method == "get" and path == "clients/portal-id/protocol-mappers/models":
    print("aud-id,sv-api-audience")
    print("cid-id,client-id")
    print("time-id,fresh-auth-time")
    print("amr-id,fresh-auth-amr")
elif method == "get" and path == "clients/observer-id/protocol-mappers/models":
    for name in state["mappers"]:
        print(name + "-id," + name)
elif method == "create" and path == "clients/observer-id/protocol-mappers/models":
    state["mappers"].append(json.loads(stdin)["name"])
elif method == "get" and path.startswith("clients/observer-id/roles/"):
    raise SystemExit(0 if state["role"] else 1)
elif method == "create" and path == "clients/observer-id/roles":
    state["role"] = True
elif method == "get" and path == "clients/observer-id/default-client-scopes":
    if "--format" in args:
        if "id,name" in joined and state["rolesScope"]:
            print("roles-id,roles")
        if "--fields name" in joined and state["invScope"]:
            print("inv.api")
    else:
        out = [{"name": "inv.api"}]
elif method == "delete" and path == "clients/observer-id/default-client-scopes/roles-id":
    state["rolesScope"] = False
elif method == "update" and path == "clients/observer-id/default-client-scopes/scope-id":
    state["invScope"] = True
elif method == "get" and path == "clients/observer-id/service-account-user":
    print("sa-id")
elif method == "get" and path == "users/sa-id/role-mappings/clients/observer-id":
    out = [{"name": "inv-node-observer"}]
elif method == "get" and path == "users/sa-id/role-mappings/realm/composite":
    out = [{"name": "offline_access"}]
elif method == "get" and path == "authentication/flows/browser/executions":
    out = [
        {"id": "pwd-exec", "providerId": "auth-username-password-form", "authenticationConfig": "pwd-config"},
        {"id": "otp-exec", "providerId": "auth-otp-form", "authenticationConfig": "otp-config"},
    ]
elif method == "get" and path == "client-scopes":
    print("scope-id,inv.api")
elif method == "get" and path == "clients/portal-id/default-client-scopes":
    if "--format" in args:
        print("inv.api")
    else:
        out = [{"name": "inv.api"}]
elif method == "get" and path == "client-scopes/scope-id":
    out = {"name": "inv.api"}
elif method == "get" and path.startswith("authentication/config/"):
    out = {"config": {}}
if out is not None:
    print(json.dumps(out))
save()
raise SystemExit(0)
'''


def _configure(tmp_path: Path, name: str, **extra_env):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is required to execute the configurator behaviour test")
    run_dir = tmp_path / name
    run_dir.mkdir()
    docker = run_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o700)
    if os.name == "nt":
        python3 = run_dir / "python3"
        python3.write_text(
            f"#!/usr/bin/env bash\nexec '{Path(sys.executable).as_posix()}' \"$@\"\n",
            encoding="utf-8",
        )
        python3.chmod(0o700)
    users = run_dir / "env-users"
    users.write_text(
        "SV_USER1=alice.synthetic\nSV_USER1_PASSWORD=synthetic-only-1\n"
        "SV_USER2=bob.synthetic\nSV_USER2_PASSWORD=synthetic-only-2\n",
        encoding="utf-8",
    )
    snapshot = run_dir / "snapshot.json"
    stub = run_dir / "checker.py"
    stub.write_text(
        "import sys, pathlib\n"
        f"pathlib.Path({str(snapshot)!r}).write_text(sys.stdin.read())\n"
        f"pathlib.Path({str(run_dir / 'argv.json')!r}).write_text(__import__('json').dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    log = run_dir / "calls.jsonl"
    env = {
        **os.environ,
        "PATH": str(run_dir) + os.pathsep + os.environ.get("PATH", ""),
        "S0_LOGIN_HOST": "idp.test",
        "SV_FAKE_DOCKER_LOG": str(log),
        "SV_FAKE_STATE": str(run_dir / "state.json"),
        "SV_IDP_USERS_ENV": str(users),
        "SV_REALM_CHECKER": str(stub),
        **extra_env,
    }
    completed = subprocess.run(
        [bash, "deploy/intranet/idp-realm.sh"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    mutations = []
    for call in calls:
        if not call or call[0] != "exec" or call[2:4] == ["sh", "-c"]:
            continue
        at = 1 + (call[1] == "-i") + 2
        if call[at] in {"create", "update", "delete", "add-roles"}:
            target = call[at + 1] if not call[at + 1].startswith("-") else " ".join(call[at + 1:])
            named = [arg for arg in call[at + 2:] if arg.startswith("clientId=")]
            mutations.append((call[at], " ".join([target, *named])))
    return completed, mutations, run_dir


def test_the_observer_run_changes_only_the_observer_client(tmp_path):
    plain, without, _ = _configure(tmp_path, "plain")
    assert plain.returncode == 0, plain.stderr
    observed, with_observer, run_dir = _configure(
        tmp_path, "observer", SV_IDP_OBSERVER_CLIENT=OBSERVER
    )
    assert observed.returncode == 0, observed.stderr

    def observer_scoped(mutation):
        method, target = mutation
        return (
            target.startswith("clients/observer-id")
            or (method, target) == ("create", f"clients clientId={OBSERVER}")
            or (method == "add-roles" and "--uid sa-id" in target and f"--cclientid {OBSERVER}" in target)
        )

    # The realm, the API client, the portal client, the scope and the users get exactly the
    # same calls with and without the observer.
    assert [m for m in with_observer if not observer_scoped(m)] == without
    added = [m for m in with_observer if observer_scoped(m)]
    assert ("create", f"clients clientId={OBSERVER}") in added
    assert ("update", "clients/observer-id") in added
    assert ("create", "clients/observer-id/roles") in added
    assert ("delete", "clients/observer-id/default-client-scopes/roles-id") in added
    assert any(m[0] == "add-roles" for m in added)
    assert not any("api-id" in m[1] or "portal-id" in m[1] for m in added)
    # The snapshot carries the observer and the checker is asked to judge it.
    snapshot = json.loads((run_dir / "snapshot.json").read_text())
    assert snapshot["clients"][OBSERVER]["serviceAccountClientRoles"] == [ROLE]
    assert json.loads((run_dir / "argv.json").read_text())[-4:] == [
        "--observer-client", OBSERVER, "--observer-role", ROLE,
    ]
    # The configurator never reads, prints or passes the generated client secret.
    assert "secret" not in observed.stdout.lower()
    calls = (run_dir / "calls.jsonl").read_text(encoding="utf-8")
    assert "client-secret\"" not in calls and "/client-secret" not in calls


def test_the_observer_is_not_applied_in_fresh_auth_only_mode(tmp_path):
    completed, mutations, _ = _configure(
        tmp_path,
        "fresh",
        SV_IDP_OBSERVER_CLIENT=OBSERVER,
        SV_IDP_APPLY_MODE="fresh-auth-only",
    )
    assert completed.returncode == 2
    assert "full mode only" in completed.stderr
    assert not any("observer-id" in target for _, target in mutations)


@pytest.mark.parametrize("name", ["sv-api", "sv-portal"])
def test_the_observer_cannot_reuse_an_existing_client(tmp_path, name):
    completed, mutations, _ = _configure(tmp_path, name, SV_IDP_OBSERVER_CLIENT=name)
    assert completed.returncode == 2 and "its own client" in completed.stderr
    assert not any(m[0] == "add-roles" for m in mutations)


def test_the_unset_observer_leaves_the_snapshot_and_checker_arguments_unchanged(tmp_path):
    completed, _, run_dir = _configure(tmp_path, "unset")
    assert completed.returncode == 0, completed.stderr
    assert set(json.loads((run_dir / "snapshot.json").read_text())["clients"]) == {"sv-api", "sv-portal"}
    assert "--observer-client" not in json.loads((run_dir / "argv.json").read_text())
