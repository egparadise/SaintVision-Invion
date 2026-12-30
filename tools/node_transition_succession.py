"""Capture and atomically transfer one unfinished transition with a fresh authorization."""
import hashlib
from pathlib import Path
import os

from node_transition_approval import require
from node_transition_ledger import admission_contract, plan_digest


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


def admission_checkpoint(conn, doc, predecessor, state, files, devices, *, successor=None):
    scope = doc["tenant"] + "/" + doc["epoch"]
    roots = conn.execute("SELECT operation::text,scope,authority,batch,generation,archive,inventory,contract,"
                         "expires FROM sv_transition.first_records").fetchall()
    require(len(roots) == 1 and roots[0][1] == scope, "exactly one scoped first record required")
    root, _, original, batch, generation, archive, inventory, contract, expiry = roots[0]
    require(batch == doc["batch"] and contract == admission_contract(doc), "first-record admission contract differs")
    require(not conn.execute("SELECT EXISTS(SELECT FROM sv_transition.operations) OR "
                             "EXISTS(SELECT FROM sv_transition.reservations)").fetchone()[0],
            "initial succession requires empty operations and reservations")
    authority = original
    if predecessor != root:
        parent = conn.execute("SELECT authority,expires FROM sv_transition.admission_successions "
                              "WHERE operation=%s AND root=%s", (predecessor,root)).fetchone()
        require(parent is not None, "unknown first-record predecessor")
        authority, expiry = parent
    require(conn.execute("SELECT clock_timestamp() >= %s",(expiry,)).fetchone()[0], "prior approval still valid")
    child = conn.execute("SELECT operation::text FROM sv_transition.admission_successions WHERE predecessor=%s",
                         (predecessor,)).fetchone()
    require(child == ((successor,) if successor else None), "first-record predecessor already consumed")
    observations = {}
    for role, details in sorted((doc["nodes"] | doc["enrollments"]).items()):
        identity = details["id"]
        node = conn.execute("SELECT recovery_epoch::text,status FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                            (doc["tenant"],identity)).fetchone()
        channel = conn.execute("SELECT version,certificate_sha256,endpoint,enabled,recovery_epoch::text,"
                               "extract(epoch from certificate_not_after)::text FROM inv.node_channels "
                               "WHERE tenant_id=%s AND node_id=%s",(doc["tenant"],identity)).fetchone()
        if role in doc["enrollments"]:
            require(not node and not channel, "reserved device already present")
        observations[role] = dict(id=identity, registration=list(node) if node else None,
                                  channel=list(channel) if channel else None,
                                  installed=device_view(devices/role,doc["deviceFiles"][role],role in doc["nodes"]))
    return dict(operation=predecessor, approval=authority, checkpoint=dict(
        phase="admitted", root=root, original=original, batch=batch, generation=generation, archive=archive,
        inventory=inventory, contract=contract, devices=observations, reservations=[],
        publicFiles={k:file_pin(path) for k,path in sorted(files.items())},
        configuredNodes=sorted(n["nodeId"] for n in state["nodes"]), stateChain=state["caBundleSHA256"]))


def transfer_admission(conn, doc, raw, signature, state, files, devices):
    bound = doc["succession"]
    # Serialize with both new operation/reservation writers and competing first-record handoffs.
    conn.execute("LOCK TABLE sv_transition.operations, sv_transition.reservations IN SHARE ROW EXCLUSIVE MODE")
    conn.execute("LOCK TABLE inv.nodes, inv.node_channels IN SHARE ROW EXCLUSIVE MODE")
    prior = conn.execute("SELECT signed_approval,signature FROM sv_transition.admission_successions "
                         "WHERE operation=%s", (doc["operation"],)).fetchone()
    if prior is not None:
        require(tuple(map(bytes,prior)) == (raw,signature) and not conn.execute(
            "SELECT 1 FROM sv_transition.admission_successions WHERE predecessor=%s", (doc["operation"],)).fetchone(),
            "first-record approval already consumed")
        require(admission_checkpoint(conn, doc, bound["operation"], state, files, devices,
                                     successor=doc["operation"]) == bound,
                "signed first-record checkpoint differs")
        return
    expected = admission_checkpoint(conn,doc,bound["operation"],state,files,devices)
    require(expected == bound, "signed first-record checkpoint differs")
    conn.execute("INSERT INTO sv_transition.admission_successions"
                 "(root,predecessor,operation,authority,expires,signed_approval,signature) "
                 "VALUES(%s,%s,%s,%s,%s,%s,%s)",
                 (bound["checkpoint"]["root"],bound["operation"],doc["operation"],hashlib.sha256(raw).hexdigest(),
                  doc["expires"],raw,signature))


def checkpoint(conn, doc, predecessor, state, files, devices):
    scope = doc["tenant"] + "/" + doc["epoch"]
    row = conn.execute("SELECT digest,phase,plan_digest,batch FROM sv_transition.operations "
                       "WHERE operation=%s AND scope=%s", (predecessor,scope)).fetchone()
    if row is None:
        return admission_checkpoint(conn,doc,predecessor,state,files,devices)
    require(row[1] not in ("superseded","complete"),
            "predecessor scope, plan or phase differs")
    slots = doc["nodes"] | doc["enrollments"]
    reservations = conn.execute("SELECT slot,node_id,csr_digest,leaf_digest FROM sv_transition.reservations "
                                "WHERE operation=%s ORDER BY slot",(predecessor,)).fetchall()
    require({r[0] for r in reservations} == set(doc["enrollments"]), "predecessor reservations differ")
    deferred = set()
    original_slots = dict(doc["enrollments"])
    for slot, identity, csr, leaf in reservations:
        proposed = doc["enrollments"][slot]
        if identity != proposed["id"]:
            cancelled = conn.execute(
                "SELECT a.previous_archive FROM sv_transition.membership_cancellations c "
                "JOIN sv_transition.membership_additions a USING(grant_id) "
                "WHERE c.operation=%s AND c.slot=%s AND a.added_node=%s AND a.phase='cancelled'",
                (predecessor,slot,identity)).fetchone()
            require(cancelled and proposed["csr"] and proposed["leaf"] and proposed["csr"] != csr
                    and proposed["leaf"] != leaf, "reservation identity differs without a cancelled slot")
            require(not conn.execute("SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND node_id=ANY(%s) "
                                     "UNION ALL SELECT 1 FROM inv.node_channels WHERE tenant_id=%s AND "
                                     "(node_id=ANY(%s) OR endpoint=%s) LIMIT 1",
                                     (doc["tenant"],[identity,proposed["id"]],doc["tenant"],
                                      [identity,proposed["id"]],proposed["endpoint"])).fetchone(),
                    "cancelled slot or replacement already registered")
            original_slots[slot] = dict(proposed,id=identity)
            deferred.add(slot)
            continue
        require(not conn.execute("SELECT 1 FROM sv_transition.membership_cancellations WHERE operation=%s AND slot=%s",
                                 (predecessor,slot)).fetchone(), "cancelled reservation needs a fresh identity")
        if csr is None and leaf is None:
            deferred.add(slot)
        else:
            require((csr, leaf) == (proposed["csr"], proposed["leaf"]), "reserved credential differs")
    require(plan_digest(dict(doc,enrollments=original_slots)) == row[2], "predecessor plan differs")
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
    previous_reservations = {r[0]: r[1] for r in bound["checkpoint"]["reservations"]}
    for slot, proposed in doc["enrollments"].items():
        if previous_reservations[slot] != proposed["id"]:
            # Keep the cancelled reservation under its original operation forever.
            conn.execute("INSERT INTO sv_transition.reservations(operation,scope,slot,node_id,csr_digest,leaf_digest) "
                         "VALUES (%s,%s,%s,%s,%s,%s)",
                         (doc["operation"],scope,slot,proposed["id"],proposed["csr"],proposed["leaf"]))
            continue
        conn.execute("UPDATE sv_transition.reservations SET operation=%s WHERE operation=%s AND slot=%s "
                     "AND NOT EXISTS (SELECT FROM sv_transition.membership_cancellations "
                     "WHERE operation=%s AND slot=%s)",(doc["operation"],predecessor,slot,predecessor,slot))
        if proposed["csr"] is not None:
            conn.execute("UPDATE sv_transition.reservations SET csr_digest=%s,leaf_digest=%s "
                         "WHERE operation=%s AND slot=%s AND csr_digest IS NULL AND leaf_digest IS NULL",
                         (proposed["csr"],proposed["leaf"],doc["operation"],slot))
    conn.execute("INSERT INTO sv_transition.preimages SELECT %s,public_files FROM sv_transition.preimages "
                 "WHERE operation=%s",(doc["operation"],predecessor))
