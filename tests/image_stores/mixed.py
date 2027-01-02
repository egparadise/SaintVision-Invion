"""NB-197's tool and the product's NB-159/160 tool as they are, with one number for all five places and with mixed ones."""
import itertools, json, os, subprocess as sp, sys, uuid
from pathlib import Path
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0; os.umask(0o077)
R = Path("/opt/saintvision/repo"); sys.path[:0] = [str(R / "tools"), str(R / "services/control-plane/src")]; SHA = os.environ["PRODUCT"]; TOOL = "/root/c19-inputs/site_inputs.py"
import founding_execution as fe
say = lambda *a: print(*a, flush=True); top = Path("/root/trial"); top.mkdir(); state = top / "state"; state.mkdir(); images = top / "images"; images.mkdir(); tenant, epoch = str(uuid.uuid4()), str(uuid.uuid4())
def put(p, raw): p.write_bytes(raw if isinstance(raw, bytes) else json.dumps(raw).encode()); return fe.digest(p.read_bytes())
index = dict(sha=SHA)
for name in ("node", "workload"):
    label = f"reviewed-{name}-linux-amd64"; raw = (Path("/srv/in") / label / "evidence.json").read_bytes(); (images / label).mkdir(); index[label] = dict(json.loads(raw), evidenceSHA256=put(images / label / "evidence.json", raw))
pin = put(images / "images.json", index); work = index["reviewed-workload-linux-amd64"]; put(state / "private-state.json", dict(tenantId=tenant, epoch=epoch, origin="fleet-founding", operation="o" * 8, approvalDigest="a" * 64, nodes=[]))
fe.TRUST.mkdir(parents=True, exist_ok=True); os.chmod(fe.TRUST, 0o700); scope = fe.TRUST / "workspace-profiles" / tenant / epoch; template = fe.candidate(SHA); P = sys.executable
def tool(*a): p = sp.run([P, "-IB", TOOL, a[0], SHA, str(state), str(images), pin, *map(str, a[1:])], capture_output=True, text=True); return p.returncode, (p.stdout + p.stderr).strip()
def want(good, what, *more):
    if not good: say("FAIL", what, *more); raise SystemExit(1)
    say("OK", what, *more)
one = lambda k: dict(template, images=[work[k]]); mark = lambda ks: fe.fingerprint(dict(default=one(ks[0]), destinations=[one(k) for k in ks[1:]]))
SAME, MIXED = ["manifest"] * 5, ["manifest"] * 4 + ["imageId"]   # PC5 shows imageId
for path in (R, state, images, Path(TOOL)):
    try: fe.secure(path); say("SEEN safe", path)
    except ValueError: say("SEEN not safe", path, [(str(q), oct(q.lstat().st_mode), q.lstat().st_uid) for q in (path, *path.parents)])
code, out = tool("preview", work["manifest"]); want(code == 0 and mark(SAME) in out, "NB-197 preview with one number", out.split("\n")[-1])
code, out = tool("preview", work["manifest"] + "," + work["imageId"]); want(code and "STOP" in out, "NB-197 takes one number only", code, out)
code, out = tool("install", work["manifest"], tenant, epoch, mark(MIXED)); want(code and "STOP" in out and not (scope / "baseline.sha256").exists(), "NB-197 install refuses the approved value of a mixed five", code, out)
code, out = tool("install", work["manifest"], tenant, epoch, mark(SAME)); want(code == 0 and "CHECKED install" in out, "NB-197 install with one number", out.split("\n")[-1])
limits = top / "limits"; limits.mkdir(); env = dict(os.environ, INV_PROVISION_DSN=os.environ["TRIAL_DSN"])
def product(mode):
    a = [P, "-B", str(R / "tools/founding_execution.py"), "--state", str(state), "--images", str(images), "--revision", SHA, "--images-sha256", pin, mode] + ([] if mode == "--bindings" else ["--limits-dir", str(limits)]); p = sp.run(a, capture_output=True, text=True, env=env, cwd=R); return p.returncode, (p.stdout + p.stderr).strip()
for mode, nb in (("--bindings", "NB-159"), ("--check", "NB-160")):
    code, out = product(mode); want(code and "PROFILE_BASELINE_DIFFERS" not in out and "UndefinedTable" in out, nb, "with one number passes the profile and reaches the tables, which this trial does not have:", out)
(scope / "baseline.sha256").write_text(mark(MIXED) + "\n")
for mode, nb in (("--bindings", "NB-159"), ("--check", "NB-160")):
    code, out = product(mode); want(code and out == "PROFILE_BASELINE_DIFFERS", nb, "with a mixed five stops:", out)
(scope / "baseline.sha256").write_text(mark(SAME) + "\n")
nodes = {s: dict(nodeId="nod_" + str(i) * 26, resources={k: fe.resource_id(tenant + "/" + epoch, "nod_" + str(i) * 26, k) for k in ("cpu", "memory")}, profile=one("manifest")) for i, s in enumerate(fe.SLOTS, 1)}; given = top / "bindings.json"; given_pin = put(given, dict(bindings=nodes, tenant=tenant, epoch=epoch))
def source(name, kinds):
    home = top / name; home.mkdir(); rows = [dict(n, profile=one(k), policyVersion="work:1") for n, k in zip(nodes.values(), kinds)]; a = put(home / "api.json", dict(identity=dict(tenant_id=tenant), workspace=dict(rows[0], destinations=rows[1:]))); w = put(home / "worker.json", dict(tenantId=tenant, renewal=dict(profileVersions=[template["version"]], policyVersions=["work:1"])))
    return tool("source", work["manifest"], tenant, epoch, mark(SAME), home, a, w, given, given_pin, "absent")
code, out = source("mixed", MIXED); want(code and "STOP" in out and not (scope / "source.path").exists(), "NB-197 source refuses server settings with a mixed five", code, out)
code, out = source("same", SAME); want(code == 0 and "SOURCE_OK" in out, "NB-197 source with one number", out.split("\n")[-1])
from inv.sandbox import SandboxProfile, compile_launch
from inv.errors import DomainError
job = dict(apiVersion="inv.saintvision.ai/v1alpha1", kind="Workload", workloadId="wld_" + "1" * 26, tenantId=tenant, projectId="prj_" + "1" * 26, workspaceId="wsp_" + "1" * 26, resources=dict(cpuMillis=100, memoryBytes=33554432, gpuCount=0, minVramBytes=0), imageDigest=work["manifest"], command=["/usr/local/bin/python3"], timeoutSeconds=30)
typed = lambda k: SandboxProfile(**dict(one(k), images=frozenset([work[k]]), executables=frozenset(template["executables"]))); compile_launch(job, typed("manifest")); say("OK a job with the first PCs' number fits their profile")
try: compile_launch(job, typed("imageId")); say("FAIL"); raise SystemExit(1)
except DomainError as e: say("OK the same job is refused by PC5's profile:", e.code)
say("MIXED_PASSED the mixed five is refused by NB-197, NB-159 and NB-160")
