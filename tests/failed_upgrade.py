"""Hosted disposable PC3 only. Previous portal and backend, synthetic OIDC."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import select

import httpx
import psycopg
from playwright.sync_api import sync_playwright, expect
from test_fabric_screen_proof import multi_actor_synthetic_idp

ORIGIN = "http://127.0.0.1:8180"
PROJECT = "prj_" + "1" * 26
USER = "usr_" + "2" * 26


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def previous(private, bundle, jwt, dsn, old):
    # Only the initial, already populated 0074 state. The old provisioning
    # command requires an active business project, account and membership.
    tenant = os.environ["FIXTURE_TENANT"]
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'prior','Prior')", (tenant,))
        c.execute("INSERT INTO public.projects(tenant_id,project_id,code,display_name) VALUES(%s,%s,'prior','Previous project')", (tenant, PROJECT))
        c.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,'Previous user')",
                  (tenant, USER, jwt.subject("requester")))
        c.execute("INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'owner')", (tenant, PROJECT, USER))
    env = dict(os.environ, PYTHONPATH=".:src:services/control-plane/src:tools",
               INV_PROVISION_DSN=dsn, INV_CONFIG_VOLUME="prior_api", INV_WORKER_CONFIG_VOLUME="prior_worker")
    run(sys.executable, "tools/provision_account.py", "--tenant", tenant, "--project", PROJECT,
        "--user", USER, "--issuer", jwt.issuer, "--sub", "requester", "--grant", "request",
        "--reason", "Previous installation fixture", "--apply", cwd=old, env=env)
    prior = private / "prior"
    prior.mkdir()
    for name in ("jwks.json", "worker-ca.pem", "worker-client.pem", "worker-client.key"):
        shutil.copyfile(bundle/name, prior/name)
    api = json.loads((bundle/"api.json").read_text())
    del api["workspace"]
    api["allowedOrigins"] = [ORIGIN]
    (prior/"api.json").write_text(json.dumps(api))
    worker = json.loads((bundle/"worker.json").read_text())
    (prior/"worker.json").write_text(json.dumps({k: worker[k] for k in ("tenantId", "tls")}))
    run("docker", "build", "-q", "-t", "prior:74", "-f", "deploy/Dockerfile.backend", ".", cwd=old)
    run(sys.executable, "tools/prepare_server_config.py", "--image", subprocess.check_output(["docker","image","inspect","-f","{{.Id}}","prior:74"],text=True).strip(), "--directory", prior,
        "--volume", "prior_api", "--worker-volume", "prior_worker", cwd=old, env=env)
    (private/"previous.env").write_text("INV_CONFIG_VOLUME=prior_api\nINV_WORKER_CONFIG_VOLUME=prior_worker\n")
    services = {}
    for s in ("postgres", "minio", "control-plane", "worker"):
        name = "saintvision-"+s if s in ("postgres", "minio") else "prior:74"
        image = subprocess.check_output(["docker", "inspect", "-f", "{{.Image}}" if name != "prior:74" else "{{.Id}}", name], text=True).strip()
        services[s] = {"imageId": image, "container": "saintvision-"+s}
    services["minio"].update(external=True, repoDigest=env["INV_MINIO_IMAGE"])
    (private/"previous.json").write_text(json.dumps(dict(schemaVersion="role-release-inspection:1",
        composeProject=os.environ["INV_RELEASE_COMPOSE_PROJECT"], services=services,
        controlEpoch=env["INV_RECOVERY_EPOCH"], alembicVersion="0074_device_withdrawal", configFiles={},
        sourceSha=subprocess.check_output(["git","rev-parse","HEAD"],cwd=old,text=True).strip())))
    override = private/"prior-images.json"
    override.write_text(json.dumps({"services": {s: {"image":"prior:74"} for s in ("control-plane", "worker")}}))
    compose = ["docker", "compose", "--project-name", env["INV_RELEASE_COMPOSE_PROJECT"],
               "-f", "docker-compose.prod.yml", "-f", override]
    run(*compose, "up", "-d", "--no-deps", "--no-build", "--wait", "--wait-timeout", "90",
        "control-plane","worker", cwd=private/"previous", env=env)
    inspected = subprocess.run([sys.executable, "tools/role_release_manifest.py", "inspect", "--expect", "legacy-four", "--manifest", private/"previous.json"],
        cwd=Path.cwd(), env=dict(env, INV_RELEASE_INSPECTION_DSN=dsn), capture_output=True, text=True)
    observation = json.loads(inspected.stdout)
    assert inspected.returncode == 0 and observation["status"] == "VERIFIED", observation
    print("Previous four services VERIFIED", flush=True)
    assert observation["configuration"] == "legacy-four" and observation["database"]["matches"]
    for name, observed in observation["services"].items():
        assert observed["running"] and observed["imageId"] == services[name]["imageId"]
        assert observed["composeProject"] == env["INV_RELEASE_COMPOSE_PROJECT"]
        if name in ("control-plane", "worker"):
            assert observed["matches"]
    # Also record external image source labels, separately from the actual IDs.
    (private/"inspection").write_text(observation["status"])
    run(*compose, "stop", "control-plane", "worker", cwd=private/"previous", env=env)


def browser(old, private, jwt):
    conf = private/"previous.conf"
    conf.write_text("""server {
      listen 127.0.0.1:8180;
      root /usr/share/nginx/html;
      location / { try_files $uri /index.html; }
      location /v1/ { proxy_pass http://127.0.0.1:8080; }
    }""")
    # A dedicated loopback listener on this runner for the previous web bundle.
    dist = old/"apps/web/dist"
    for path in [dist, *dist.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    run("docker", "run", "-d", "--network", "host", "-v", f"{dist}:/usr/share/nginx/html:ro",
        "-v", f"{conf}:/etc/nginx/conf.d/default.conf:ro", "nginx:alpine")
    run("curl", "-fsS", "--retry", "15", "--retry-all-errors", "--retry-delay", "1", "-o", "/dev/null", ORIGIN)
    with multi_actor_synthetic_idp(jwt, ORIGIN) as config, sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.add_init_script("window.__SAINTVISION_CONFIG__ = "+json.dumps(config("requester"))+";")
        page.goto(ORIGIN)
        with page.expect_response(lambda r: r.url.split("?")[0] == ORIGIN+"/v1/projects" and r.request.method == "GET") as got:
            page.get_by_role("button", name="조직 계정으로 로그인").click()
        assert got.value.status == 200 and PROJECT in got.value.text()
        expect(page.get_by_role("button", name="로그아웃")).to_be_visible()
        b.close()


def rehearse(private, bundle, jwt, dsn):
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.environ["GITHUB_ACTIONS"] == "true"
    old = Path(os.environ["RUNNER_TEMP"])/"old74"
    previous(private, bundle, jwt, dsn, old)
    run("bash", "tests/failed_upgrade.sh")
    report = Path("dist/failed-upgrade.json")
    data = json.loads(report.read_text())
    start = time.monotonic()
    env = dict(os.environ, PYTHONPATH=".:src:services/control-plane/src:tools")
    with subprocess.Popen([sys.executable, "tools/lan_pilot.py", "--state", private/"pilot", "observe"],
                          cwd=old, env=env, stdout=subprocess.PIPE, text=True) as observer:
        try:
            for _ in range(2):
                assert select.select([observer.stdout], [], [], 20)[0]
                event = json.loads(observer.stdout.readline())
                assert event.get("time") and event["nodes"] and observer.poll() is None
            data["seconds"]["previous-observer"] = time.monotonic()-start
            start = time.monotonic()
            with httpx.Client(base_url="http://127.0.0.1:8080") as client:
                assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200
                assert client.get("/v1/session").status_code == 401
                session = client.get("/v1/session", headers={"Authorization": "Bearer "+jwt.token("requester")})
                assert session.status_code == 200 and session.json()["subjectId"] == jwt.subject("requester")
            data["seconds"]["previous-session"] = time.monotonic()-start
            start = time.monotonic()
            browser(old, private, jwt)
            data["seconds"]["browser-login-project"] = time.monotonic()-start
        finally:
            observer.terminate()
    data["syntheticIdP"] = True
    data["previousBackendAndPortal"] = subprocess.check_output(["git","rev-parse","HEAD"],cwd=old,text=True).strip()
    report.write_text(json.dumps(data, indent=2))
    run("bash", "tests/failed_upgrade.sh", "resume")
    print(report.read_text())
    assert (private/"inspection").read_text() == "VERIFIED"
