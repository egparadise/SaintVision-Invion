"""Capture and atomically transfer one unfinished transition with a fresh authorization."""
import hashlib
from pathlib import Path
import os

from node_transition_approval import require
from node_transition_ledger import plan_digest


def file_pin(path):
    if not path.exists():
        return None
    require(path.is_file() and not path.is_symlink(), "unexpected public inventory file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def device_view(mount,layout,required):
    # Each directory must be the independently authenticated live read-only device
    # export. An absent export must never look like an empty new-node directory.
    # A bind mount can have the same device number as its parent. Linux
    # mountinfo identifies that mount even when ismount() cannot.
    encoded = os.fsencode(mount)
    for char in (b"\\", b" ", b"\t", b"\n"):
        encoded = encoded.replace(char, ("\\%03o" % char[0]).encode())
    entries = Path("/proc/self/mountinfo").read_bytes().splitlines()
    require(any(line.split()[4] == encoded for line in entries)
            and os.statvfs(mount).f_flag & os.ST_RDONLY,
            "live read-only device mount required")
    paths = {key: mount / layout[key] for key in ("ca", "leaf", "policy")}
    if "policyDirectory" in layout:
        # The approved /state bind is exactly the state child of the /config export.
        state = mount / "state"
        require(not state.is_symlink() and state.is_dir() and os.statvfs(state).f_flag & os.ST_RDONLY,
                "live read-only state directory required")
        paths["policy"] = state / layout["policy"]
    view = {key: file_pin(path) for key, path in paths.items()}
    require(not required or all(view.values()),"missing installed public configuration")
    return view


def checkpoint(conn, doc, predecessor, state, files, devices):
    scope = doc["tenant"] + "/" + doc["epoch"]
    row = conn.execute("SELECT digest,phase,plan_digest,batch FROM sv_transition.operations "
                       "WHERE operation=%s AND scope=%s", (predecessor,scope)).fetchone()
    require(row and row[1] not in ("superseded","complete") and row[2] == plan_digest(doc),
            "predecessor scope, plan or phase differs")
    slots = doc["nodes"] | doc["enrollments"]
    reservations = conn.execute("SELECT slot,node_id,csr_digest,leaf_digest FROM sv_transition.reservations "
                                "WHERE operation=%s ORDER BY slot",(predecessor,)).fetchall()
    require({r[0] for r in reservations} == set(doc["enrollments"]), "predecessor reservations differ")
    deferred = set()
    for slot, identity, csr, leaf in reservations:
        proposed = doc["enrollments"][slot]
        require(identity == proposed["id"], "reservation identity differs")
        if csr is None and leaf is None:
            deferred.add(slot)
        else:
            require((csr, leaf) == (proposed["csr"], proposed["leaf"]), "reserved credential differs")
    observations = {}
    for role, details in sorted(slots.items()):
        identity = details["id"]
        record = conn.execute("SELECT recovery_epoch::text FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                              (doc["tenant"],identity)).fetchone()
        channel = conn.execute("SELECT version,certificate_sha256,endpoint,enabled,recovery_epoch::text "
                               "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                               (doc["tenant"],identity)).fetchone()
        if role in deferred:
            require(not record and not channel, "unbound reservation already registered")
            installed = None  # No installation is authorized for an unbound identity.
        else:
            installed = device_view(devices/role, doc["deviceFiles"][role], role in doc["nodes"])
        observations[role] = dict(id=identity,registration=list(record) if record else None,
                                  channel=list(channel) if channel else None,installed=installed)
    return dict(operation=str(predecessor),approval=row[0],checkpoint=dict(
        phase=row[1],batch=row[3], devices=observations, reservations=list(map(list,reservations)),
        publicFiles={k:file_pin(path) for k,path in sorted(files.items())},
        configuredNodes=sorted(n["nodeId"] for n in state["nodes"]),
        stateChain=state["caBundleSHA256"]))


def transfer(conn, doc, raw, state, files, devices):
    bound = doc["succession"]
    scope = doc["tenant"] + "/" + doc["epoch"]
    predecessor = bound["operation"]
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(scope,)).fetchone()[0],
            "another transition writer is active")
    conn.execute("LOCK TABLE inv.nodes, inv.node_channels IN SHARE ROW EXCLUSIVE MODE")
    require(checkpoint(conn,doc,predecessor,state,files,devices)==bound,
            "signed predecessor checkpoint differs from current state")
    conn.execute("UPDATE sv_transition.operations SET phase='superseded' WHERE operation=%s",(predecessor,))
    conn.execute("INSERT INTO sv_transition.operations(operation,scope,digest,plan_digest,batch,phase,predecessor) "
                 "VALUES(%s,%s,%s,%s,%s,%s,%s)",(doc["operation"],scope,hashlib.sha256(raw).hexdigest(),
                 plan_digest(doc),doc["batch"],bound["checkpoint"]["phase"],predecessor))
    conn.execute("UPDATE sv_transition.reservations SET operation=%s WHERE operation=%s",
                 (doc["operation"],predecessor))
    for slot, proposed in doc["enrollments"].items():
        if proposed["csr"] is not None:
            conn.execute("UPDATE sv_transition.reservations SET csr_digest=%s,leaf_digest=%s "
                         "WHERE operation=%s AND slot=%s AND csr_digest IS NULL AND leaf_digest IS NULL",
                         (proposed["csr"],proposed["leaf"],doc["operation"],slot))
    conn.execute("INSERT INTO sv_transition.preimages SELECT %s,public_files FROM sv_transition.preimages "
                 "WHERE operation=%s",(doc["operation"],predecessor))
