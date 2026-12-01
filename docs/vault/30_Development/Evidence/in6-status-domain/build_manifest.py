"""Build the pre-incident expected manifest from committed evidence only.

Usage:
  python -I build_manifest.py <repo>            # write manifest + provenance next to this file
  python -I build_manifest.py <repo> --check    # rebuild in memory and compare byte-for-byte

Rules this script enforces, so the expectation cannot come from the restored clone:
  * Every value is read with `git show <CUTOFF>:<path>`. Working-tree files, the restored
    clone, live hosts and private receipts are not read.
  * Each source blob must equal the pinned blob id, and each source must first appear in a
    commit at or before CUTOFF (2026-11-08T11:22:02+09:00). The next commit on that branch
    is from 2026-11-18, after the incident.
  * A value goes into the manifest only when a source states it directly or two sources
    agree. Anything else stays in "unknowns" and the acceptance SQL does not check it.
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

CUTOFF = "44af9eff71ae45da8171d5831e74bf37096be6b0"
CUTOFF_TIME = "2026-11-08T11:22:02+09:00"
BRANCH = "agent/codex/fleet-five-orchestration-20261105"
API_SHA = "96afd799d49717fd40e4ddabd538d82accbe1958"
EV = "docs/vault/30_Development/Evidence/fleet5-20261105-root/"

# id -> (path relative to EV, pinned git blob id)
SOURCES = {
    "S01": ("cpu-project-principal-readonly-20261107.json", "c27ae8fefabe"),
    "S02": ("cpu-operator-role-readonly-20261107.json", "f20b539570b4"),
    "S03": ("cpu-vertical-current-affinity-readonly-20261107.json", "1645b005f779"),
    "S04": ("pc3-actual-cpu-pilot-r1/pc3-standard-observer-start-r1/continuity-readonly-r1.json", "296e3d760ecb"),
    "S05": ("pc3-actual-cpu-pilot-r1/pc3-cpu-pki-r1/receipt.json", "cc374050e107"),
    "S06": ("pc3-actual-cpu-pilot-r1/pc3-admission-apply-r1/receipt.json", "effa57b603a2"),
    "S07": ("three-pc-actual-cpu-pilot-r1/pc24-pilot-ca-signing-r1/receipt.json", "5a8d58599760"),
    "S08": ("three-pc-actual-cpu-pilot-r1/pc24-admission-r1/receipt.json", "e6090ccd55dd"),
    "S09": ("pc3-api96-frontend905-deploy-r1/schema0068-apply-once.json", "98511361094d"),
    "S10": ("pc3-api96-frontend905-deploy-r1/actual-owner-api-verification.json", "44eb2851deb3"),
    "S11": ("pc3-api96-frontend905-deploy-r1/stage_pc3_api96_protected_config_r1.py.txt", "a81037b144b4"),
    "S12": ("pc3-e4e07-real-deploy-and-dashboard-contract-r1/actual-canonical-API-inputs/session.json", "a162aade3993"),
    "S13": ("pc3-e4e07-real-deploy-and-dashboard-contract-r1/actual-canonical-API-inputs/permission.json", "45632447932e"),
    "S14": ("pc3-e4e07-real-deploy-and-dashboard-contract-r1/actual-canonical-API-inputs/receipt.json", "cd95d2124b55"),
    "S15": ("three-owned-node-process-reconnect-r1/root-independent-metadata-verification.json", "12206dbf5ea8"),
    "S16": ("current-three-node-renewal-plan-a3c698-root-verified-r1/receipt.json", "50d2c9fd5d52"),
}
# Deployed-code facts the mapping relies on (path at API_SHA).
CODE = {
    "C01": ("services/control-plane/src/inv/identity.py", "public_subject(): oidc: + sha256(json [issuer, sub])"),
    "C02": ("services/control-plane/src/inv/control.py", "project nodes route lists inv.project_nodes WHERE enabled"),
    "C03": ("services/control-plane/src/inv/node_channels.py", "certificate_sha256 = SHA-256 of the node certificate DER"),
    "C04": ("services/control-plane/src/inv/business_auth.py", "permission resolves user via inv.business_subjects, not public.users.external_subject"),
    "C05": ("deploy/intranet/idp-up.sh", "Keycloak image pin 26.4.7, IdP PostgreSQL 16.10"),
    "C06": ("migrations/versions/0001_s02_baseline.py",
            "CHECK users.status IN (active,suspended,retired) and projects.status IN (active,archived); no later migration to 0068 alters them"),
}
# Value domains the deployed schema enforces (C06). An evidence value outside them cannot be a real row.
USER_STATUSES = ("active", "suspended", "retired")
PROJECT_STATUSES = ("active", "archived")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def load(repo):
    srcs, docs = {}, {}
    for sid, (rel, pin) in SOURCES.items():
        path = EV + rel
        blob = git(repo, "rev-parse", f"{CUTOFF}:{path}").decode().strip()
        if pin and not blob.startswith(pin):
            raise SystemExit(f"{sid}: blob {blob} does not match pinned {pin}")
        first = git(repo, "log", "--diff-filter=A", "--format=%H %cI", CUTOFF, "--", path).decode().split("\n")
        first = [x for x in first if x][-1].split(" ")
        git(repo, "merge-base", "--is-ancestor", first[0], CUTOFF)  # raises if not an ancestor
        raw = git(repo, "show", f"{CUTOFF}:{path}")
        srcs[sid] = {"path": path, "blob": blob, "sha256": hashlib.sha256(raw).hexdigest(),
                     "first_commit": first[0], "first_commit_time": first[1]}
        docs[sid] = raw.decode("utf-8") if path.endswith(".txt") else json.loads(raw)
    code = {}
    for cid, (path, claim) in CODE.items():
        code[cid] = {"path": path, "commit": API_SHA, "blob": git(repo, "rev-parse", f"{API_SHA}:{path}").decode().strip(),
                     "claim": claim}
        text = git(repo, "show", f"{API_SHA}:{path}").decode("utf-8")
        needle = {"C01": "def public_subject", "C02": "p.enabled ORDER BY n.node_id",
                  "C03": "cert.fingerprint(hashes.SHA256()).hex()", "C04": "FROM inv.business_subjects WHERE subject_id",
                  "C05": "# 26.4.7",
                  "C06": ("status IN ('active','suspended','retired')\", name=\"status_allowed\"",
                          "status IN ('active','archived')\", name=\"status_allowed\"")}[cid]
        for n in (needle,) if isinstance(needle, str) else needle:
            if n not in text:
                raise SystemExit(f"{cid}: '{n}' not found in {path}@{API_SHA}")
    return srcs, docs, code


def build(repo):
    srcs, d, code = load(repo)
    prov = []

    def bind(field, value, *basis, note=None):
        prov.append({"field": field, "value": value, "basis": list(basis), **({"note": note} if note else {})})
        return value

    def same(*vals):
        if len(set(json.dumps(v, sort_keys=True) for v in vals)) != 1:
            raise SystemExit(f"sources disagree: {vals}")
        return vals[0]

    def recorded(*vals, allowed=None):
        # Both cited sources must state the same non-empty string; the manifest then uses it.
        v = same(*vals)
        if not isinstance(v, str) or not v.strip():
            raise SystemExit(f"value not recorded: {vals}")
        if allowed is not None and v not in allowed:
            raise SystemExit(f"value outside the deployed schema domain {allowed}: {v!r}")
        return v

    def flag(v):
        # A recorded boolean only; a missing, null or non-boolean value is not evidence.
        if type(v) is not bool:
            raise SystemExit(f"flag not recorded: {v!r}")
        return v

    s01, s02, s03, s09, s10 = d["S01"], d["S02"], d["S03"], d["S09"], d["S10"]
    tenant = same(s01["tenant"], s01["businessProject"]["tenant_id"], s02["tenant"],
                  s03["currentConfigIdentity"]["tenant"], d["S12"]["tenantId"], d["S05"]["remote"]["tenant"])
    epoch = same(s02["expectedEpoch"], s03["currentConfigIdentity"]["epoch"], d["S05"]["remote"]["epoch"])
    assert s01["SQLSessionReadOnly"] and s02["transactionReadOnly"] and s03["namedCurrentDemoDB"]["SQLSessionReadOnly"]
    assert s09["remote"]["source"] == API_SHA and s09["remote"]["headAfter"] == ["0068_first_workspace_intent"]
    assert s10["source"] == API_SHA and d["S14"]["backendSource"] == API_SHA

    portal = same(s01["businessProject"]["project_id"], s02["project"], s03["currentConfigIdentity"]["manifestPortalProject"],
                  d["S13"]["projectId"], d["S14"]["projectId"])
    kernel_only = s03["currentConfigIdentity"]["manifestKernelProject"]
    present = sorted(x["project_id"] for x in s03["namedCurrentDemoDB"]["selectedKernelProjectsPresent"])
    assert present == sorted([portal, kernel_only])
    user = same(s01["businessUser"]["user_id"], s01["chosenBusinessUserId"], d["S13"]["userId"])
    mapping = s01["issuerQualifiedSubjectMappings"]
    assert len(mapping) == 1 and mapping[0]["enabled"] is True
    subject = same(mapping[0]["subject_id"], d["S12"]["subjectId"])
    grant = s01["kernelGrants"]
    assert len(grant) == 1 and grant[0]["subject_id"] == subject
    grant_flags = {k: flag(grant[0].get(k)) for k in ("can_request", "can_approve", "enabled")}
    link_enabled = flag(s01["businessProjectLink"].get("enabled"))
    s13 = d["S13"]
    role = recorded(s01["projectMember"].get("role_code"), s13.get("roleCode"))
    account_status = recorded(s01["businessUser"].get("status"), s13.get("userStatus"), allowed=USER_STATUSES)
    project_status = recorded(s01["businessProject"].get("status"), s13.get("projectStatus"), allowed=PROJECT_STATUSES)
    issuer = "https://127.0.0.1:8443/realms/saintvision"
    assert f"issuer='{issuer}'" in d["S11"] and "'audience':'sv-api','client_ids':['sv-portal']" in d["S11"]

    # Node identity -> certificate: PKI receipts name node + NodeDER_SHA256; admission receipts
    # carry the channel row that was committed. Join them on the certificate hash.
    pki = {d["S05"]["remote"]["node"]: d["S05"]["remote"]}
    for r in d["S07"]["remote"]["results"]:
        pki[r["node"]] = r
    applied = [d["S06"]["remote"]] + [x["remote"] for x in d["S08"]["receipts"] if x["mode"] == "APPLY"]
    channels = {}
    for a in applied:
        assert a["actualAdmission"] == "COMMITTED_ACKNOWLEDGED" and a["after"]["project_links"] == 1 and a["currentEpochMatches"]
        hits = [n for n, p in pki.items() if p["NodeDER_SHA256"] == a["channel"]["certificate_sha256"]]
        assert len(hits) == 1
        channels[hits[0]] = a["channel"]
    api_nodes = {x["nodeId"]: x for x in s10["currentProjectNodes"]}
    later = {x["nodeId"]: x for x in d["S15"]["nodes"]}
    assert set(api_nodes) == set(channels) == set(later) and len(channels) == 3
    assert all(x["status"] == "online" for x in api_nodes.values())
    assert all(x["sameIdentityAndImage"] and x["allConfigCertificatePrivateKeyAndStateHashesUnchanged"] for x in later.values())
    assert d["S16"]["actualRenewal"] is False
    for n, p in pki.items():
        req = p["publicAdmissionRequest"]
        assert req["tenantId"] == tenant and req["recoveryEpoch"] == epoch and req["projectId"] == portal and req["nodeId"] == n
    legacy = [x for x in d["S04"]["tenantNodeStatuses"] if x["node_id"] not in channels]
    assert len(legacy) == 1
    nd = s03["namedCurrentDemoDB"]
    assert nd["currentTenantNodesAllEpochs"] == 1 and sum(x["count"] for x in nd["currentTenantEpochNodesByStatus"]) == 1
    counts = s09["remote"]["selectedTenantRowCountsUnchanged"]

    bind("tenants[0].tenant_id", tenant, "S01", "S02", "S03", "S05", "S12")
    bind("control_epoch", epoch, "S02", "S03", "S05", note="inv.control_epoch read with a read-only session; also bound into every node SPIFFE URI")
    bind("idp.issuer", issuer, "S11", note="the issuer the deployed API verified tokens against on 2026-11-08")
    bind("idp.clients", ["sv-api", "sv-portal"], "S11", note="audience sv-api, client sv-portal")
    bind("idp.keycloak_version_prefix", "26.4", "C05")
    bind("accounts[0].user_id", user, "S01", "S13")
    bind("accounts[0].status", account_status, "S01", "S13", "C06")
    bind("accounts[0].external_subject", subject, "S01", "S12", note="inv.business_subjects.subject_id; the API session subject for the same login")
    bind("accounts[0].user_external_subject_recorded", False, "C04",
         note="no pre-incident record shows public.users.external_subject itself; the kernel API resolves users through inv.business_subjects")
    bind("accounts[0].idp", "found by derived subject (kc_sub not recorded)", "S12", "C01")
    bind("projects[0]", portal, "S01", "S02", "S03", "S13", "S14")
    bind("projects[0].status/kernel_link", [project_status, link_enabled], "S01", "S13", "C06",
         note="status from S01 and S13 within the C06 domain; kernel_link from S01")
    bind("projects[1]", kernel_only, "S03", note="inv.projects only; no public.projects or business link recorded")
    bind("memberships[0].role_code", role, "S01", "S13")
    bind("grants[0]", grant[0], "S01")
    for n in sorted(channels):
        pc3 = n == d["S05"]["remote"]["node"]
        bind(f"nodes[{n}].channel", channels[n], "S05" if pc3 else "S07", "S06" if pc3 else "S08", "C03")
        bind(f"nodes[{n}].kernel_status", api_nodes[n]["status"], "S10", "S15",
             note="online at 01:03 KST; same identity, certificate and state hashes after the 06:49 KST restart")
        bind(f"project_nodes[{portal}/{n}].enabled", True, "S10", "C02")
    bind(f"nodes[{legacy[0]['node_id']}]", legacy[0], "S04", "S03", note="tenant node with the same epoch; no project link and no channel recorded")
    bind("tenants[0].count_floors", counts, "S09", note="tenant-scoped counts right after the reviewed 0068 apply; runtime code never deletes these rows")

    def node(n, ch):
        return {"tenant_id": tenant, "node_id": n, "planes": ["inv"], "kernel_status": api_nodes[n]["status"],
                "recovery_epoch": epoch, "channel_certificate_sha256": ch["certificate_sha256"],
                "channel_endpoint": ch["endpoint"], "channel_version": ch["version"], "channel_enabled": ch["enabled"]}

    manifest = {
        "manifest_version": 1,
        "synthetic": False,
        "source": {
            "kind": "pre_incident_record",
            "reference": f"git {CUTOFF}:{EV} (branch {BRANCH}, cutoff {CUTOFF_TIME}); per-field basis in baseline/provenance.json",
            "captured_at": "2026-11-08T06:49:35+09:00",
            "evidence_cutoff_commit": CUTOFF,
            "deployed_api_source": API_SHA,
        },
        "exhaustive": False,
        "expected_pg_major": 16,
        "control_epoch": epoch,
        "idp": {"realm": "saintvision", "issuer": issuer, "keycloak_version_prefix": "26.4", "clients": ["sv-api", "sv-portal"]},
        "tenants": [{"tenant_id": tenant, "kernel": True,
                     "count_floors": {k: counts[k] for k in ("public.users", "public.workspaces", "inv.nodes", "inv.resources")}
                                     | {"inv.node_channels": len(channels), "inv.project_nodes": len(channels), "inv.projects": 2}}],
        "accounts": [{"tenant_id": tenant, "user_id": user, "external_subject": subject, "status": account_status,
                      "user_external_subject_recorded": False, "kernel_subject": True, "kernel_enabled": True,
                      "idp_enabled": True}],
        "projects": [
            {"tenant_id": tenant, "project_id": portal, "status": project_status, "kernel_linked": True, "kernel_enabled": link_enabled},
            {"tenant_id": tenant, "project_id": kernel_only, "planes": ["inv"], "kernel_linked": False},
        ],
        "memberships": [{"tenant_id": tenant, "project_id": portal, "user_id": user, "role_code": role}],
        "grants": [{"tenant_id": tenant, "project_id": portal, "subject_id": subject, **grant_flags}],
        "nodes": [node(n, channels[n]) for n in sorted(channels)] + [
            {"tenant_id": tenant, "node_id": legacy[0]["node_id"], "planes": ["inv"],
             "kernel_status": legacy[0]["status"], "recovery_epoch": epoch}],
        "project_nodes": [{"tenant_id": tenant, "project_id": portal, "node_id": n, "enabled": True} for n in sorted(channels)],
        "unknowns": [
            "Which database in the clone is the deployed one: no public pre-incident record names it (IN-2). Run the SQL on the only non-template app DB and record its name.",
            "The other 3 public.users rows of this tenant (count floor 4 is enforced; their identities are not).",
            "The second enabled approver subject mapping reported as a count in S01.",
            "public.tenants.slug, public.projects.code, project display names.",
            "Whether the 4 kernel nodes also have public.nodes rows (planes limited to inv).",
            "The Keycloak sub (user_entity.id) of the owner account; only its derived subject is recorded.",
            "Any change between 2026-11-08T11:22:02+09:00 and the incident (heartbeats, renewals, new rows). Status drift is WARN; count floors only bound from below.",
        ],
    }
    out = {"manifest": manifest,
           "provenance": {"cutoff_commit": CUTOFF, "cutoff_time": CUTOFF_TIME, "branch": BRANCH,
                          "sources": srcs, "code": code, "bindings": prov}}
    return out


def dump(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def main():
    repo = Path(sys.argv[1])
    here = Path(__file__).resolve().parent
    out = build(repo)
    m, p = dump(out["manifest"]), dump(out["provenance"])
    targets = {here / "pre-incident-expected-manifest.json": m, here / "provenance.json": p}
    if "--check" in sys.argv[2:]:
        bad = [str(t.name) for t, b in targets.items() if not t.is_file() or t.read_bytes() != b]
        print(json.dumps({"check": "FAIL" if bad else "PASS", "differs": bad}))
        raise SystemExit(1 if bad else 0)
    for t, b in targets.items():
        t.write_bytes(b)
    print(json.dumps({"written": [t.name for t in targets], "manifest_sha256": hashlib.sha256(m).hexdigest()}))


if __name__ == "__main__":
    main()
