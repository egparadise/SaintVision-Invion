---
doc_id: "HIST-S01-DISPOSABLE-INPUTS-20261202"
title: "S01 disposable operator input verification"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-02T14:56:00+09:00"
source_of_truth: "Git"
task_ids: ["S01-BE", "S01-ST"]
---

# Item 1 · S01 operator inputs

Codex tested task_c69ffa45de99 on the isolated egparadise/invion-s01-preflight-dec02 branch. Source bdac371d22a32fa208052e2ce7f17a02dee5577f matched remote integration/all-agents-unified. The collector and tests matched open PR 142 exactly. Reused the no-input result recorded in 0c737025 and ec8e71c8 on the same collector: exit 2, nine blocked checks, U1–U6 blocked. References: SPEC-S01-READINESS-PREFLIGHT-001 v1.3.0, CLAUDE-S01-REMAINING-ACCEPTANCE-001 v1.0.0 and ADR-100.

## Fixture results and operator handoff

The complete fixture produced nine passing checks, all six groups PASS and exit 0. Each row below is an independent omission from that fixture. All six omissions produced exit 2. HTTPS, DNS and read-only PostgreSQL responses were simulated locally. Certificate signatures were checked against a temporary CA and generated leaves. Storage receipts and attestation were disposable and used a simulated reachability result.

| Group | Omitted from fixture | Blocked groups | Operator input still required |
|---|---|---|---|
| U1 | Topology field | U1, U5, U6 | Device owner confirms the protected ADR-100 inventory has four workers and one CP-colocated node counted once. |
| U2 | Session credential | U2 | Identity owner supplies issuer, audience, client IDs, JWKS, issuance procedure, HTTPS base URL and an authorized session token. |
| U3 | Fifth registered identity and leaf | U3, U5 | PKI owner supplies the Node CA, five registered node chains and matching protected pilot state, HTTPS settings endpoint and authorized operator access. Supply HTTP trust roots when needed. |
| U4 | Portal DNS group | U1, U4, U5, U6 | DNS owner supplies approved CP, portal, IdP and five node names with resolution from the operator network. |
| U5 | One CPU capacity | U1, U5, U6 | Device owners supply five measured inventories with identities, certificates, OS, roles, CPU/RAM/GPU/disk/network, capacity, allowed resources and folders, NTP source and skew, plus protected state with read-only access to the pilot snapshot. |
| U6 | Separate storage attestation | U6 | Storage operator supplies product, endpoint, bucket and reissued credential through the protected channel, confirms the object-store setting, and provides a fresh operational PUT/GET/hash/DELETE/cleanup receipt with operator/profile/runbook attestation bound to its code SHA and observation time. |

The shared inventory requirement explains the U1/U5/U6 dependencies. A valid inventory shape alone does not establish the physical topology or authorize a storage profile. The direct DNS and chain checks now depend on their respective names or identities and fingerprints. A missing hardware field previously suppressed both. An authenticated 200 with an empty body previously passed the session boundary. The check now uses the same SessionView contract as the API. Malformed inventory enum values yield a redacted FAIL, unmeasurable NTP skew fails, and the registration check requires a true provisioning flag.

On Windows with Python 3.14.7, the focused pre-fix session/DNS regressions failed (2 failed, exit 1) and the certificate regression failed (1 failed, exit 1). After repair, python -m pytest -q tests/test_s01_readiness_preflight.py -k "not without_any_input" passed 55 tests, exit 0. The deselected no-input case is covered by the earlier receipt. The default Python 3.10 failed collection on StrEnum; the repository virtual environment provided the supported interpreter.

Next owner: Claude independently reviews the isolated changes. Operators deliver protected inputs, then Codex runs the redacted preflight. S01-BE and S01-ST remain operationally blocked.
