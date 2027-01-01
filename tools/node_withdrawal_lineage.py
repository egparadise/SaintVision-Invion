"""Connect a permanent withdrawal to the latest committed batch.

A lineage starts at the previous withdrawal or at the regular departure of the withdrawn device,
whichever came first. Its ordered steps are the later withdrawals, departures, replacement and
batches. Every step is checked against signed approvals and the close ledger. Each device must
advance by exactly one version in every batch it stays in.
"""
import json
from types import SimpleNamespace
from uuid import UUID

from node_transition_approval import HEX, NODE, digest, require, unique
from node_withdrawal_membership import replacement

SCHEMA = "saintvision/withdrawal-lineage/v1"
COMMIT = "saintvision/committed-fleet/v1"
DEPARTURE = {"approvalSha256", "archiveSha256", "originalCommitSha256"}
STEPS = {
    "withdrawal": {"kind", "receiptSha256"},
    "departure": {"kind"} | DEPARTURE,
    "replacement": {"kind", "grantId", "approvalSha256", "slot", "nodeId", "certificate"},
    "batch": {"kind", "batchSha256", "archiveSha256", "devices", "commits"},
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def pin(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def commit_digest(tenant, epoch, batch, commits):
    """The committed-fleet digest of node_overlap_recovery, from its stored receipt digests."""
    return digest(canonical(dict(purpose=COMMIT, tenant=tenant, epoch=epoch, batchSha256=batch,
                                 commits=[dict(nodeId=node, receiptSha256=commits[node]) for node in sorted(commits)])))


def reference(item):
    """The only departure facts a withdrawal repeats. Everything else is read from the departure."""
    return {name: item[name] for name in sorted(DEPARTURE)}


def departure_facts(doc, approval, archive, commit):
    """Reduce one verified regular departure to the facts a withdrawal depends on."""
    from node_renewal_survivors import uses_next
    return dict(approvalSha256=approval, archiveSha256=archive, originalCommitSha256=commit,
                nodeId=doc["removedNodeId"], batchSha256=doc["batchSHA256"], generation=doc["generation"],
                revokedVersion=doc["revokedVersion"], installed=uses_next(doc),
                certificate=doc["nextCertificate"] if uses_next(doc) else doc["oldCertificate"],
                remaining={row["nodeId"]: row["channelVersion"] for row in doc["remaining"]})


def regular_departures(conn, state, references=()):
    """Return verified regular departures by device, or None before that ledger is installed.

    A login without access to the ledger reads only the referenced ones through its read function.
    """
    tenant, epoch = state["tenantId"], state["epoch"]
    if conn.execute("SELECT to_regclass('inv.renewal_departures')").fetchone()[0] is None:
        return None
    if conn.execute("SELECT has_table_privilege('inv.renewal_departures','SELECT')").fetchone()[0]:
        from node_renewal_survivors import history
        records = history(conn, state)
        rows = {row[0]: row[1:] for row in conn.execute("""SELECT a.removed_node,a.approval_sha,z.archive_sha,
            a.original_commit FROM inv.renewal_departures a LEFT JOIN inv.renewal_departure_closures z
            USING(tenant,epoch,authorization_id) WHERE a.tenant=%s AND a.epoch=%s""", (tenant, epoch))}
        require(set(rows) == set(records) and all(rows[node][0] == sha and (rows[node][1] is None) == (archive is None)
                                                  for node, (_, sha, archive) in records.items()),
                "departure ledger changed")
        return {node: departure_facts(doc, *rows[node]) for node, (doc, _, _) in records.items()}
    from node_renewal_survivors import recorded_departure
    found = {}
    for item in references:
        row = conn.execute("""SELECT approval,signatures,applied_at,archive_sha
            FROM sv_transition.renewal_departure_read(%s,%s,%s)""",
            (tenant, epoch, item["originalCommitSha256"])).fetchall()
        require(len(row) == 1, "referenced departure is missing or ambiguous")
        raw, signatures, applied, archive = row[0]
        doc = recorded_departure(conn, bytes(raw), signatures, applied)
        require((doc["tenant"], doc["epoch"], doc["originalCommitSHA256"])
                == (tenant, epoch, item["originalCommitSha256"]), "departure belongs to another scope")
        found[doc["removedNodeId"]] = departure_facts(doc, digest(bytes(raw)), archive, item["originalCommitSha256"])
    return found


def closed(departures, item):
    """Find the closed departure that a signed reference names."""
    require(isinstance(item, dict) and all(pin(item.get(name)) for name in DEPARTURE), "invalid departure reference")
    match = [row for row in (departures or {}).values() if row["approvalSha256"] == item["approvalSha256"]]
    require(len(match) == 1 and match[0]["archiveSha256"] is not None and reference(match[0]) == reference(item),
            "signed reference differs from the closed departure")
    return match[0]


def same_position(departure, remaining):
    """No batch has been committed between this departure and the signed survivors."""
    return all(departure["remaining"].get(row["nodeId"]) == row["channelVersion"] for row in remaining)


def references(record):
    return [step for step in (record["from"], *record["steps"]) if step["kind"] == "departure"]


def parse(raw):
    record = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(record, dict) and set(record) == {"schema", "from", "steps"} and record["schema"] == SCHEMA
            and raw == canonical(record) and isinstance(record["steps"], list) and record["steps"],
            "withdrawal lineage differs")
    for step in (record["from"], *record["steps"]):
        require(isinstance(step, dict) and step.get("kind") in STEPS and set(step) == STEPS[step["kind"]],
                "unknown withdrawal lineage step")
    require(record["from"]["kind"] in ("withdrawal", "departure"), "lineage starts at an unknown record")
    return record


class Fleet:
    """The live roster while the steps are applied in order."""

    def __init__(self, start, receipts, departures):
        self.receipts, self.departures = receipts, departures
        self.slots, self.retired, self.path = {}, set(), []
        self.latest, self.waiting, self.vacant = None, [], False
        if start["kind"] == "withdrawal":
            row = self.receipt(start)
            self.versions = {item["nodeId"]: item["channelVersion"] for item in row["remaining"]}
            self.withdrawn(row)
        else:
            row = closed(departures, start)
            self.versions = dict(row["remaining"])
            self.retired.add(row["nodeId"])
            self.path.append(row["approvalSha256"])

    def receipt(self, step):
        require(step["receiptSha256"] in self.receipts, "lineage names an unknown withdrawal")
        return self.receipts[step["receiptSha256"]]

    def withdrawn(self, row):
        self.slots = {item["slot"]: item["nodeId"] for item in row["remaining"]}
        self.retired.add(row["removedNodeId"])
        self.latest, self.vacant = row, True
        self.path.append(row["receiptSha256"])

    def advance(self, node, remaining):
        """0 when the record matches this roster now, 1 when it matches after the next batch, else None."""
        if set(remaining) != set(self.versions)-{node}:
            return None
        ahead = {version-self.versions[name] for name, version in remaining.items()}
        return ahead.pop() if ahead in ({0}, {1}) else None

    def leave(self, node, remaining, batch):
        ahead = self.advance(node, remaining)
        require(ahead is not None, "departure does not match the preceding roster")
        if ahead:
            self.waiting.append(batch)
        self.versions.pop(node, None)
        self.slots = {slot: name for slot, name in self.slots.items() if name != node}

    def apply(self, step):
        if step["kind"] == "withdrawal":
            row = self.receipt(step)
            require(self.latest is None or row["generation"] == self.latest["generation"]+1, "withdrawal order differs")
            known = {name: slot for slot, name in self.slots.items()}
            self.leave(row["removedNodeId"], {item["nodeId"]: item["channelVersion"] for item in row["remaining"]}, None)
            require(all(known.get(item["nodeId"], item["slot"]) == item["slot"] for item in row["remaining"]),
                    "withdrawal slots differ from the lineage")
            self.withdrawn(row)
        elif step["kind"] == "departure":
            row = closed(self.departures, step)
            require(row["nodeId"] in self.versions, "departure does not match the preceding roster")
            require(row["revokedVersion"] in (self.versions[row["nodeId"]]+1, self.versions[row["nodeId"]]+2),
                    "departure revoked another channel version")
            self.leave(row["nodeId"], row["remaining"], row["batchSha256"])
            self.retired.add(row["nodeId"])
            self.path.append(row["approvalSha256"])
        else:
            require(self.vacant and not self.waiting and step["slot"] == self.latest["removedSlot"]
                    and pin(step["certificate"]) and pin(step["approvalSha256"])
                    and str(UUID(step["grantId"])) == step["grantId"], "replacement does not follow the withdrawal")
            self.slots = replacement(self.slots, step["slot"], step["nodeId"], self.retired)
            self.versions[step["nodeId"]] = 1
            self.vacant = False

    def batch(self, step, *, last):
        devices, archived = step["devices"], step["archiveSha256"] is not None
        require(pin(step["batchSha256"]) and isinstance(devices, dict) and set(devices) == set(self.versions)
                and all(NODE.fullmatch(node) for node in devices), "batch roster does not continue the lineage")
        require(all(batch in (None, step["batchSha256"]) for batch in self.waiting), "departure belongs to another batch")
        require(archived or last and not self.waiting, "unfinished batch inside the lineage")
        require(not archived or pin(step["archiveSha256"]), "invalid batch archive digest")
        for node, device in devices.items():
            require(set(device) == {"channelVersion", "certificate", "closeSha256"}
                    and type(device["channelVersion"]) is int and device["channelVersion"] == self.versions[node]+1
                    and pin(device["certificate"])
                    and (pin(device["closeSha256"]) if archived else device["closeSha256"] is None),
                    "device channel does not advance by exactly one version")
            self.versions[node] = device["channelVersion"]
        if last:
            commits = step["commits"]
            require(isinstance(commits, dict) and set(devices) <= set(commits) <= set(devices) | self.retired
                    and all(pin(value) for value in commits.values()), "current batch commits differ")
        else:
            require(step["commits"] is None, "only the current batch carries commits")
        self.waiting, self.vacant = [], False


def replay(raw, *, receipts, departures, tenant, epoch, origin):
    """Rebuild the roster of ``origin``. ``receipts`` are the verified earlier withdrawals by digest."""
    record = parse(raw)
    fleet = Fleet(record["from"], receipts, departures)
    batches = [index for index, step in enumerate(record["steps"]) if step["kind"] == "batch"]
    require(batches and len({record["steps"][index]["batchSha256"] for index in batches}) == len(batches),
            "lineage requires each later batch once")
    for index, step in enumerate(record["steps"]):
        if step["kind"] == "batch":
            fleet.batch(step, last=index == batches[-1])
        else:
            fleet.apply(step)
    final = record["steps"][batches[-1]]
    require(not fleet.waiting and commit_digest(tenant, epoch, final["batchSha256"], final["commits"]) == origin,
            "lineage does not end at the committed batch")
    return record, fleet


def verify_ledger(conn, record, *, receipts, departures, tenant, epoch, authorizations):
    """Compare every step with the immutable close and replacement records."""
    rows = conn.execute("""SELECT s.node_id,s.channel_version,s.certificate_sha256,s.evidence_digest
        FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
        WHERE o.scope=%s AND o.phase IN ('complete','superseded')""", (tenant+"/"+epoch,)).fetchall()
    closes = {}
    for node, version, certificate, evidence in rows:
        closes.setdefault((node, version), set()).add((certificate, evidence))
    fleet = Fleet(record["from"], receipts, departures)
    require(all(len(closes.get(item, ())) == 1 for item in fleet.versions.items()), "starting survivors were not closed")
    latest = record["from"].get("receiptSha256")
    for step in record["steps"]:
        if step["kind"] == "withdrawal":
            latest = step["receiptSha256"]
        elif step["kind"] == "batch" and step["archiveSha256"] is not None:
            require(all(closes.get((node, item["channelVersion"])) == {(item["certificate"], item["closeSha256"])}
                        for node, item in step["devices"].items()), "batch closes differ from the ledger")
        elif step["kind"] == "replacement":
            from node_replacement_registration import approved
            row = conn.execute("""SELECT e.withdrawal_id::text,e.node_id,e.certificate,e.approval,e.signatures
                FROM sv_transition.replacement_enrollments e JOIN sv_transition.replacement_readiness r USING(grant_id)
                WHERE e.grant_id=%s""", (step["grantId"],)).fetchone()
            require(row is not None and row[:3] == (authorizations[latest], step["nodeId"], step["certificate"])
                    and digest(bytes(row[3])) == step["approvalSha256"], "replacement record differs")
            grant = approved(bytes(row[3]), row[4])
            require((grant["tenant"], grant["epoch"], grant["id"], grant["slot"], grant["added"], grant["certificate"],
                     grant["disposition"]["withdrawalReceiptSha256"]) ==
                    (tenant, epoch, step["grantId"], step["slot"], step["nodeId"], step["certificate"], latest),
                    "replacement approval belongs to another withdrawal")


def verify_origin(conn, doc, receipt, evidence, chain, authorizations, departures):
    """Require an unbroken signed and recorded path from every earlier record to the signed batch."""
    tenant, epoch, origin = receipt["tenant"], receipt["epoch"], receipt["originalCommitSha256"]
    needed = []
    if chain and chain[-1]["originalCommitSha256"] != origin:
        needed.append(chain[-1]["receiptSha256"])
    if "departure" in doc:
        left = closed(departures, doc["departure"])
        require((left["nodeId"], left["revokedVersion"], left["certificate"])
                == (receipt["removedNodeId"], doc["channelVersion"], doc["certificate"]),
                "withdrawal differs from the closed departure")
        if not same_position(left, receipt["remaining"]):
            needed.append(left["approvalSha256"])
    if not needed:
        require("lineage" not in doc and "lineage" not in evidence, "unexpected withdrawal lineage")
        return
    require("lineage" in doc and "lineage" in evidence and digest(evidence["lineage"]) == doc["lineage"],
            "withdrawal from a later batch requires its complete lineage")
    receipts = {row["receiptSha256"]: row for row in chain}
    scope = dict(receipts=receipts, departures=departures, tenant=tenant, epoch=epoch)
    record, fleet = replay(evidence["lineage"], origin=origin, **scope)
    require(set(needed) <= set(fleet.path), "lineage omits an earlier departure or withdrawal")
    live = {row["nodeId"]: row["channelVersion"] for row in receipt["remaining"]}
    if "departure" not in doc:
        live[receipt["removedNodeId"]] = doc["channelVersion"]-1
    slots = {node: slot for slot, node in doc["original"].items()}
    require(fleet.versions == live and all(slots[node] == slot for slot, node in fleet.slots.items()),
            "signed fleet differs from its lineage")
    verify_ledger(conn, record, authorizations=authorizations, **scope)


class Builder:
    """Write the steps from the finished batches. Verification repeats every check on the result."""

    def __init__(self, start, chain, departures):
        self.receipts = {row["receiptSha256"]: row for row in chain}
        self.departures = departures or {}
        self.fleet, self.start, self.steps = Fleet(start, self.receipts, departures), start, []
        done = set(self.fleet.path)
        self.pending = SimpleNamespace(
            departures=sorted((row for row in self.departures.values() if row["archiveSha256"] is not None
                               and row["approvalSha256"] not in done), key=lambda row: row["generation"]),
            withdrawals=[row for row in chain if self.fleet.latest is None
                         or row["generation"] > self.fleet.latest["generation"]])

    def add(self, step):
        self.fleet.apply(step)
        self.steps.append(step)

    def settle(self, staying=None):
        """Add records that belong here. One made during the next batch counts only if that device never closed it."""
        while True:
            for row in self.pending.departures:
                present = row["nodeId"] in self.fleet.versions
                ahead = self.fleet.advance(row["nodeId"], row["remaining"]) if present else None
                if ahead == 0 or ahead == 1 and staying is not None and row["nodeId"] not in staying:
                    self.pending.departures.remove(row)
                    self.add(dict(kind="departure", **reference(row)))
                    break
            else:
                for row in self.pending.withdrawals:
                    ahead = self.fleet.advance(row["removedNodeId"], {
                        item["nodeId"]: item["channelVersion"] for item in row["remaining"]})
                    if ahead == 0 or ahead == 1 and staying is not None and row["removedNodeId"] not in staying:
                        self.pending.withdrawals.remove(row)
                        self.add(dict(kind="withdrawal", receiptSha256=row["receiptSha256"]))
                        break
                else:
                    return

    def batch(self, step, *, last):
        self.fleet.batch(step, last=last)
        self.steps.append(step)

    def finish(self):
        self.settle()
        return canonical(dict(schema=SCHEMA, steps=self.steps, **{"from": self.start}))
