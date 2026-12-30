"""Remove one guard check at a time; run the author's tests; report CAUGHT/SURVIVED."""
import json, os, pathlib, shutil, subprocess, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "tools/node_restore_guard.py").read_text()
M = [
 ("M01 pg_stat_activity", "AND NOT EXISTS (SELECT FROM pg_stat_activity a WHERE a.datid=d.oid AND a.pid<>pg_backend_pid())", "AND TRUE"),
 ("M02 prepared xacts", "AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())", "AND TRUE"),
 ("M03 subscription", "AND NOT EXISTS (SELECT FROM pg_subscription WHERE subdbid=d.oid AND subenabled),", "AND TRUE,"),
 ("M04 datallowconn/slot fence", "SELECT (NOT d.datallowconn OR (", "SELECT (TRUE OR ("),
 ("M05 in recovery", "AND NOT pg_is_in_recovery()", "AND TRUE"),
 ("M06 reader write privilege", 'require(not writable, "READER_HAS_WRITE_PRIVILEGE")', "pass"),
 ("M07 reader role attributes", 'require(not conn.execute("SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication FROM pg_roles WHERE rolname=current_user").fetchone()[0],', "require(True,"),
 ("M08 large objects", 'require(not conn.execute("SELECT EXISTS (SELECT FROM pg_largeobject_metadata)").fetchone()[0],', "require(True,"),
 ("M09 inventory equality (sample)", 'require({ns+"."+name for ns,name,*_ in rels} == set(inventory), "RELATION_INVENTORY")', "pass"),
 ("M10 storage persistence/foreign", 'require(persistence == "p" and kind != "f", "UNSUPPORTED_STORAGE")', "pass"),
 ("M11 sequence cache", 'require(cache and cache[0] == 1, "SEQUENCE_CACHE_UNOBSERVABLE")', "pass"),
 ("M12 during-scan fence", 'require(fence(conn) == (db, wal, open_slot), "DURING_SCAN_CHANGE")', "pass"),
 ("M13 database identity", 'require(old["db"] == new["db"], "DATABASE_IDENTITY")', "pass"),
 ("M14 generation", 'require(old["generation"] == new["generation"], "GENERATION")', "pass"),
 ("M15 WAL equality", 'require(old["wal"] == new["wal"], "INTERVENING_WAL")', "pass"),
 ("M16 data diff", 'raise Refused("DATA_CHANGED", {k:dict(v) for k,v in counts.items() if v})', "pass"),
 ("M17 relation identity", 'require((category, oid, kind) == (current_category, current_oid, current_kind), "RELATION_IDENTITY")', "pass"),
 ("M18 backup mismatch", 'require(hmac.compare_digest(body["backup"], backup_hash(backup)), "BACKUP_MISMATCH")', "pass"),
 ("M19 handoff re-sample", 'compare(body["state"], sample(conn, inventory, generation, key))', "pass"),
 ("M20 handoff fence identity/WAL", 'require(identity == body["state"]["db"] and wal == body["state"]["wal"], "HANDOFF_CHANGED")', "pass"),
 ("M21 backup changed during hash", 'require(before == identity(), "BACKUP_CHANGED")', "pass"),
 ("M22 row_security off", 'conn.execute("SET LOCAL row_security = off")', "pass"),
 ("M23 seal compare", "compare(prior, sample(conn, inventory, generation, key))", "pass"),
 ("M24 phase domain in tag", 'b"node-restore-guard/v1\\0" + domain + b"\\0" + raw', 'b"node-restore-guard/v1\\0" + b"\\0" + raw'),
 ("M25 dedicated autocommit reader", 'require(conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE, "DEDICATED_READER")', "pass"),
 ("M26 compare relation keys", 'require(old["tables"].keys() == new["tables"].keys(), "RELATION_INVENTORY")', "pass"),
 ("M27 row identity", 'require(not pk and contents[k][0] == val, "ROW_IDENTITY")', "pass"),
 ("M28 backup regular file", 'require(stat.S_ISREG(info.st_mode) and info.st_size > 0, "BACKUP_FILE")', "pass"),
 ("M29 other logins with CONNECT", "has_database_privilege(r.oid,d.oid,'CONNECT')", "FALSE"),
 ("M30 PUBLIC CONNECT", "WHERE x.grantee=0 AND x.privilege_type='CONNECT')", "WHERE FALSE)"),
 ("M31 connection limit 1", "d.datconnlimit=1", "TRUE"),
 ("M32 FROM ONLY", "FROM ONLY {}", "FROM {}"),
]
results = []
for label, old, new in M:
    n = SRC.count(old)
    if n != 1:
        results.append((label, f"PATTERN_COUNT_{n}")); print(label, f"PATTERN_COUNT_{n}", flush=True); continue
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "tools").mkdir(); (d / "tests").mkdir()
        (d / "tools/node_restore_guard.py").write_text(SRC.replace(old, new))
        shutil.copy(ROOT / "tests/pg_restore_guard.py", d / "tests/")
        r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests/pg_restore_guard.py"],
                           cwd=d, capture_output=True, text=True, timeout=600)
        verdict = "SURVIVED" if r.returncode == 0 else "CAUGHT"
        failing = [l for l in r.stdout.splitlines() if l.startswith("FAILED")][:1]
        results.append((label, verdict)); print(f"{label:40s} {verdict} {failing}", flush=True)
print(json.dumps(results))
