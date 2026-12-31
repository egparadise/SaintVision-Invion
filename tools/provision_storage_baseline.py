"""Record a first expectation, then verify one contributed file on its serving node."""
from dataclasses import asdict
import json
import os
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from provision_node_execution import Parser, Refused, audit, channel, digest, installer, require
from inv.node_transport import NodeTLSClient
from inv.state import TERMINAL
from inv.storage_sampling import SampleItem, new_challenge, verify_sample


def snapshot(cur, a):
    actor = installer(cur, a.tenant, True)
    identity = (a.tenant, a.node)
    run = cur.execute(
        """SELECT state,version,attempt FROM inv.runs
           WHERE tenant_id=%s AND project_id=%s AND run_id=%s FOR SHARE""",
        (a.tenant, a.project, a.run),
    ).fetchone()
    require(run and run["state"] not in TERMINAL and run["state"] != "recovering", "RUN_NOT_CURRENT")
    binding, status = channel(cur, identity, True)
    require(status == "online", "NODE_NOT_ONLINE")
    root = cur.execute(
        """SELECT node_id,normalized_path,version,registered_by_user_id FROM public.storage_contributions
           WHERE tenant_id=%s AND contribution_id=%s AND status='active' FOR SHARE""",
        (a.tenant, a.contribution),
    ).fetchone()
    require(root and (root["node_id"], root["normalized_path"], root["version"]) ==
            (a.node, a.root, a.root_version), "FOLDER_CHANGED")
    loc = cur.execute(
        """SELECT relative_path,version,byte_size,ready,checksum_sha256,verified_at,
                  catalogued_at,uri,kind FROM public.data_locations
           WHERE tenant_id=%s AND contribution_id=%s AND project_id=%s AND location_id=%s
           FOR UPDATE""",
        (a.tenant, a.contribution, a.project, a.location),
    ).fetchone()
    require(loc and (loc["relative_path"], loc["version"], loc["byte_size"]) ==
            (a.path, a.version, a.size), "LOCATION_CHANGED")
    require(not loc["ready"] and loc["checksum_sha256"] is None and loc["verified_at"] is None,
            "BASELINE_ALREADY_SET")
    count = cur.execute(
        """SELECT count(*) AS n FROM public.data_locations
           WHERE tenant_id=%s AND contribution_id=%s""",
        (a.tenant, a.contribution),
    ).fetchone()["n"]
    now = cur.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS t").fetchone()["t"]
    challenge = new_challenge(
        channel=binding, project_id=a.project, run_id=a.run, contribution_id=a.contribution,
        root_version=a.root_version, catalogued=count, now=now,
        items=(SampleItem(a.location, a.version, a.path, a.size, a.sha256),),
    )
    # Bind the immutable request, not the nonce or its short validity window.
    detail = dict(project=a.project, run=a.run, location=a.location, contribution=a.contribution,
                  rootVersion=a.root_version, locationVersion=a.version, size=a.size, sha256=a.sha256,
                  binding=digest([actor, asdict(binding), root, loc, run]))
    return actor, challenge, detail


def initial_sample(conn, a, client):
    identity = (a.tenant, a.node)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        actor, challenge, detail = snapshot(cur, a)
        registration = digest(detail)
        if a.register:
            audit(cur, actor, identity, "storage-expectation", a.reason,
                  dict(detail, registration=registration))
            return {"registration": registration, "ready": False}
        require(a.verify == registration, "REGISTRATION_CHANGED")
        require(cur.execute(
            """SELECT 1 FROM public.audit_events
               WHERE tenant_id=%s AND actor_type='system' AND actor_id=%s AND target_type='node'
               AND target_id=%s AND action='node.provision.storage-expectation'
               AND outcome='allow' AND detail->>'registration'=%s LIMIT 1""",
            (a.tenant, actor, a.node, registration),
        ).fetchone(), "REGISTRATION_REQUIRED")

    # No catalogue lock across I/O. A retry always requests a fresh signed observation.
    envelope, certificate = client.storage_sample(challenge.channel, challenge)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        _, current, after = snapshot(cur, a)
        require(after == detail and current.channel == challenge.channel, "REGISTRATION_CHANGED")
        sample = verify_sample(challenge, envelope, certificate_der=certificate, now=current.issued_at)
        require(sample.sample_healthy and sample.sampled == sample.examined == 1, "SAMPLE_MISMATCH")
        cur.execute("SET LOCAL ROLE inv_app")
        cur.execute(
            """UPDATE public.data_locations
               SET checksum_sha256=%s, verified_at=to_timestamp(%s), ready=true
               WHERE tenant_id=%s AND project_id=%s AND contribution_id=%s AND location_id=%s
                 AND version=%s AND relative_path=%s AND byte_size=%s
                 AND NOT ready AND checksum_sha256 IS NULL AND verified_at IS NULL""",
            (a.sha256, sample.observed_at, a.tenant, a.project, a.contribution, a.location,
             a.version, a.path, a.size),
        )
        require(cur.rowcount == 1, "LOCATION_CHANGED")
        cur.execute("RESET ROLE")
        audit(cur, actor, identity, "storage-verified", a.reason,
              dict(detail, registration=registration, observedAt=sample.observed_at,
                   challengeSha256=sample.challenge_sha256, payloadSha256=sample.payload_sha256))
    return {"registration": registration, "ready": True}


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    for name in ("tenant", "project", "run", "node", "contribution", "root", "location",
                 "path", "sha256", "reason"):
        parser.add_argument("--" + name, required=True)
    for name in ("size", "version", "root-version"):
        parser.add_argument("--" + name, required=True, type=int)
    for name in ("ca", "cert", "key"):
        parser.add_argument("--" + name, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--register", action="store_true")
    mode.add_argument("--verify")
    try:
        a = parser.parse_args(argv)
        require(str(UUID(a.tenant)) == a.tenant and 1 <= len(a.reason.strip()) <= 200, "INVALID_INPUT")
        client = None
        if not a.register:
            require(a.ca and a.cert and a.key, "TLS_REQUIRED")
            client = NodeTLSClient(ca_file=a.ca, certificate_file=a.cert, key_file=a.key)
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
            result = initial_sample(conn, a, client)
        print(json.dumps(result))
        return 0
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
    except Exception as exc:
        print(json.dumps({"refused": "CHECK_CONNECTION_AND_INPUT", "kind": type(exc).__name__}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
