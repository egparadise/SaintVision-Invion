"""NB-400, NB-402 and NB-404 pasted into a real root terminal. Disposable GitHub machine only.
Real: PostgreSQL 16 with every migration of the candidate, NB-256 open and close, the product's collector and readiness tools, git.
Stand-ins: NB-231's two files are written here, the tenant is empty, and for the verdicts an empty database cannot give the collector's answer is prepared."""
import hashlib, json, os, re, secrets, shutil, subprocess as sp
from pathlib import Path
import field_term as ft
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
SHA, TENANT = "825de23c349467ee959921bf426ded0194bdb7a8", "00000000-0000-4000-8000-000000000001"
REPO, SRC, E, OUT = Path("/opt/saintvision/repo"), Path("/opt/saintvision/s12-source"), Path("/root/SaintVision-Private-Evidence-825de23c"), Path("/root/new-data")
PY, WEB = "/opt/saintvision/venv/bin/python", Path(os.environ["WEB_PROOF"]); PW, BPW = secrets.token_hex(32), secrets.token_hex(32); os.umask(0o077); passed = []
def sh(*a, ok=True, **k):
    r = sp.run([str(x) for x in a], capture_output=True, text=True, **k); assert r.returncode == 0 or not ok, (a[:3], (r.stdout + r.stderr)[-1500:].replace(PW, "*").replace(BPW, "*")); return r.stdout.strip()
def sql(q): return sh("docker", "exec", "-i", "saintvision-postgres", "psql", "-XAtq", "-U", "postgres", "-d", "saintvision", "-v", "ON_ERROR_STOP=1", input=q)
def rows(): return hashlib.sha256(re.sub(r"(?m)^\\(un)?restrict .*$", "", sh("docker", "exec", "saintvision-postgres", "pg_dump", "-U", "postgres", "-d", "saintvision")).encode()).hexdigest()
def put(p, raw, mode=0o600): p = Path(p); p.write_bytes(raw.encode() if isinstance(raw, str) else raw); p.chmod(mode); return p
def tree(p=E): return {str(x): (x.lstat().st_mode, x.read_bytes() if x.is_file() else None) for x in sorted([p, *p.rglob("*")])} if p.exists() else {}
shell = ft.Shell("bash", "--norc", "--noprofile", "-i"); code, out = shell.paste(ft.text("T1", REPO=REPO, APPROVED_SHA=SHA, PRIVATE="/root/private")); assert out.count("=/") == 3 and "중단" not in out, out
def paste(n, **kw):
    code, out = shell.paste(ft.text(str(n), **kw) if kw else ft.B[str(n)]); assert PW not in out and BPW not in out; return code, out
def good(label, n, want, **kw):
    code, out = paste(n, **kw)
    if code != 0 or not re.search(want, out): print(out[-3000:]); raise SystemExit(f"FAILED {label} exit {code}")
    passed.append(label); print("OK", label, flush=True); return out
def bad(label, n, want, same=True, **kw):
    before = tree(); code, out = paste(n, **kw)
    if not code or want not in out: print(out[-3000:]); raise SystemExit(f"NOT REFUSED {label} exit {code}")
    assert not same or tree() == before, label + " changed something"
    passed.append(label); print("REFUSED", label, flush=True); return out

# 400
N = dict(SRC="none", NAME="none"); add = lambda src, name: dict(STEP="add", SRC=src, NAME=name)
f = put("/root/result.txt", "SAME\nREPORT SAVED\n"); bad("400 check before make", 400, "STEP=make를 먼저", STEP="check", **N); bad("400 add before make", 400, "STEP=make를 먼저", **add(f, "D7-pc3-results.txt"))
good("400 make", 400, r"EVIDENCE_OK PC3 0\n", STEP="make", **N); good("400 make again", 400, r"EVIDENCE_OK PC3 0\n", STEP="make", **N); assert E.stat().st_mode & 0o7777 == 0o700
good("400 add", 400, r"EVIDENCE_ADDED D7-pc3-results.txt [0-9a-f]{64}\nEVIDENCE_OK PC3 1\n", **add(f, "D7-pc3-results.txt")); bad("400 same name", 400, "덮지 않습니다", **add(f, "D7-pc3-results.txt"))
for name in ("results.txt", "D7-../x", "D0-results.txt", "SHA256SUMS"): bad("400 name " + name, 400, "STEP에 맞는 칸만", **add(f, name))
bad("400 words with check", 400, "STEP에 맞는 칸만", STEP="check", SRC=f, NAME="none")
for label, text in {"private key": "-----BEGIN OPENSSH PRIVATE KEY-----\n", "age key": "AGE-SECRET-KEY-1" + "Q" * 20, "token": "eyJhbGciOiJS.eyJzdWIiOiIx.c2ln", "address": "postgresql://a:b1234567@h/d", "json": '{"access_token": "abcdefghij"}', "word": "POSTGRES: password=abcdefghij"}.items():
    bad("400 secret " + label, 400, "넣지 않았습니다", **add(put("/root/secret.txt", text), "D7-secret.txt"))
good("400 ordinary words", 400, "EVIDENCE_ADDED", **add(put("/root/plain.json", '{"tokenStatus": 200, "credentialExported": false, "url": "https://127.0.0.1:18443/x"}'), "D8-login.json"))
bad("400 empty", 400, "빈 파일", **add(put("/root/empty", ""), "D7-empty.txt")); os.symlink(f, "/root/link.txt"); bad("400 link", 400, "절대 경로의 파일이 아닙니다", **add("/root/link.txt", "D7-link.txt"))
put(E / "D7-cut.txt", f.read_bytes()); bad("400 unlisted", 400, "목록과 다른 파일이 있습니다", STEP="check", **N); good("400 cut off before the list", 400, "EVIDENCE_OK PC3 3", **add(f, "D7-cut.txt"))
old = (E / "D7-cut.txt").read_bytes(); put(E / "D7-cut.txt", "changed"); bad("400 changed", 400, "D7-cut.txt", STEP="check", **N); bad("400 add while changed", 400, "D7-cut.txt", **add(f, "D7-more.txt")); put(E / "D7-cut.txt", old)
(E / "D7-cut.txt").chmod(0o644); bad("400 readable by others", 400, "주인이나 권한이", STEP="check", **N); (E / "D7-cut.txt").chmod(0o600); good("400 check", 400, "EVIDENCE_OK PC3 3", STEP="check", **N)

# 402
git = lambda *a: sh("git", "-C", REPO, *a)
before = (git("rev-parse", "HEAD"), git("for-each-ref"), git("status", "--porcelain", "--ignored"))
(REPO / "x").write_text("x"); bad("402 dirty", 402, "REPO가 승인 커밋이 아니거나"); (REPO / "x").unlink()
refs = git("for-each-ref", "--format=%(refname) %(objectname)", "refs/remotes").splitlines(); assert refs
for r in refs: git("update-ref", "-d", r.split()[0])
bad("402 not in the remote's history", 402, "REPO가 승인 커밋이 아니거나")
for r in refs: git("update-ref", *r.split())
git("update-index", "--assume-unchanged", "README.md"); bad("402 hidden change", 402, "REPO가 승인 커밋이 아니거나"); git("update-index", "--no-assume-unchanged", "README.md"); assert not SRC.exists() and not list(SRC.parent.glob("s12-source*"))
bad("404 no copy", 404, "NB-402의 사본이 없습니다", TENANT=TENANT, WEB="none", ONSITE="none", MANIFEST="none")
tree40 = git("rev-parse", "HEAD^{tree}"); good("402", 402, "S12_SOURCE_READY " + tree40); good("402 again", 402, "S12_SOURCE_READY " + tree40); assert before == (git("rev-parse", "HEAD"), git("for-each-ref"), git("status", "--porcelain", "--ignored"))
(SRC / "tools/provenance.py").open("a").write("#\n"); bad("402 changed copy", 402, "이미 있는 사본이 맞지"); sh("git", "-C", SRC, "checkout", "-q", "--", "tools/provenance.py"); good("402 as it was", 402, "S12_SOURCE_READY")

# the database as S4 leaves it, with archiving on
for d, mode in (("/root/wal", 0o777), ("/root/base", 0o700)): Path(d).mkdir(); Path(d).chmod(mode)
sh("docker", "volume", "create", "t-db"); sh("docker", "run", "-d", "--name", "saintvision-postgres", "-p", "127.0.0.1:5432:5432", "-e", "POSTGRES_PASSWORD=" + PW, "-e", "POSTGRES_DB=saintvision", "-v", "t-db:/var/lib/postgresql/data", "-v", "/root/wal:/wal_archive", "postgres:16", "postgres", "-c", "archive_mode=on", "-c", "archive_command=test ! -f /wal_archive/%f && cp %p /wal_archive/%f", "-c", "wal_level=replica")
sh("bash", "-c", "for i in $(seq 60); do docker exec saintvision-postgres pg_isready -h 127.0.0.1 -U postgres -d saintvision && exit 0; sleep 1; done; exit 1")
sh(PY, "-m", "alembic", "upgrade", "head", cwd="/opt/trial-product", env=dict(os.environ, INV_MIGRATION_DSN=f"postgresql+psycopg://postgres:{PW}@127.0.0.1:5432/saintvision"))
sql(f"CREATE ROLE sv_runtime LOGIN PASSWORD '{BPW}'; CREATE ROLE sv_business LOGIN PASSWORD '{BPW}'; GRANT inv_kernel TO sv_runtime; GRANT inv_app TO sv_business")
cols = sql("SELECT string_agg(column_name||':'||data_type||':'||is_nullable||':'||coalesce(column_default,'-'), ', ') FROM information_schema.columns WHERE table_schema='public' AND table_name='tenants'"); print("public.tenants", cols)
need = [c.split(":")[0] for c in cols.split(", ") if ":NO:" in c and c.endswith(":-") and not c.startswith("tenant_id:")]
sql(f"INSERT INTO public.tenants(tenant_id{''.join(',' + c for c in need)}) VALUES('{TENANT}'{''.join(chr(44) + chr(39) + 'trial' + chr(39) for c in need)})")
box = json.loads(sh("docker", "inspect", "saintvision-postgres"))[0]; OUT.mkdir(); raw = json.dumps(dict(project="second", postgres=dict(container=box["Id"], image=box["Image"], volume="t-db"))); put(OUT / "data-services.json", raw); PIN = hashlib.sha256(raw.encode()).hexdigest()
put(OUT / "server.env", f"INV_RELEASE_COMPOSE_PROJECT=second\nINV_POSTGRES_VOLUME=t-db\nPOSTGRES_PASSWORD={PW}\nINV_BUSINESS_DSN=postgresql+psycopg://sv_business:{BPW}@postgres:5432/saintvision\n")
# which of the accounts that are there can answer at all
can = {}
for who, word in (("sv_business", BPW), ("sv_runtime", BPW), ("postgres", PW)):
    r = sp.run([PY, "-B", "tools/operational_readiness.py", "--tenant", TENANT, "--acceptance-evidence", "--json"], cwd=SRC, capture_output=True, text=True, env=dict(PATH=os.environ["PATH"], PYTHONPATH=f"{SRC}/src:{SRC}/services/control-plane/src", INV_READINESS_DSN=f"host=127.0.0.1 dbname=saintvision user={who} password={word} options='-c default_transaction_read_only=on'")); can[who] = "error" not in json.loads(r.stdout)
print("READERS", can, flush=True); assert can == dict(sv_business=False, sv_runtime=False, postgres=True)

# 404
W = dict(TENANT=TENANT, WEB=WEB, ONSITE="none", MANIFEST="none"); DB = dict(OUT=OUT, PIN=PIN, WHO="none")
put("/root/wrong.json", "{}"); bad("404 other proof", 404, "FAILED", **{**W, "WEB": "/root/wrong.json"}); bad("404 no pitr.json", 404, "pitr.json", **W)
put("/etc/saintvision/pitr.json", json.dumps(dict(archive="/root/none", backups="/root/base"))); bad("404 no archive folder", 404, "보관 폴더가 없습니다", **W); put("/etc/saintvision/pitr.json", json.dumps(dict(archive="/root/wal", backups="/root/base")))
bad("404 before NB-256", 404, "먼저 NB-256을 붙입니다", **W); good("256 open", 256, "INSTALL_DB_OPEN|/run/sv-install-db", STEP="open", LEDGER="none", **DB)
bad("404 another tenant", 404, "그 조직이 없습니다", **{**W, "TENANT": TENANT[:-1] + "9"}); shell.paste("export CI=true"); bad("404 in an automatic run", 404, "자동 시험용", **W); shell.paste("unset CI")
state = rows(); out = good("404", 404, r"S12_RECORDED FAIL PASS=\d+ FAIL=\d+ NOT_OBSERVED=\d+ BLOCKED_EXTERNAL=\d+\nS12_ITEM database-recovery-drill-passed-with-targets \w+\nS12_ITEM operational-rpo-rto-measured \w+\nS12_ITEM real-pitr-target-time-recovery \w+\n이 결과는 통과가 아닙니다", **W); assert rows() == state, "the database changed"
doc = json.loads(next((E / "D8-s12").glob("*.json")).read_text()); items = {k: v["status"] for k, v in doc["items"].items()}; print("ITEMS", json.dumps(items), flush=True)
assert items["pitr-configuration-possible"] == items["pitr-rehearsal-dry-run-observed"] == items["web-smoke-journeys"] == "PASS" and doc["verdict"] == "FAIL" and items["release-manifest-recorded"] == "BLOCKED_EXTERNAL"
assert doc["provenance"]["remoteReachable"] is True and doc["provenance"]["working_tree_clean_status"] is True and not doc["provenance"]["unpushedHeadAllowed"] and not doc["provenance"]["dirtyTreeAllowed"]
held = b"".join(p.read_bytes() for p in (E / "D8-s12").iterdir()); assert PW.encode() not in held and TENANT.encode() not in held and {p.stat().st_mode & 0o777 for p in (E / "D8-s12").iterdir()} == {0o600}
good("400 check after 404", 400, "EVIDENCE_OK PC3 7", STEP="check", **N); bad("404 a second time", 404, "이미 수집을 시작했습니다", **W); good("402 copy still clean", 402, "S12_SOURCE_READY")
# the raw files of the drill: refused before the folder is taken, or judged by the real collector
RAW = Path("/root/onsite"); RAW.mkdir(mode=0o700); put("/root/manifest.json", "{}"); put(RAW / "real-pitr-target-time-recovery.json", "{}"); R = {**W, "ONSITE": str(RAW), "MANIFEST": "/root/manifest.json"}
def again(): shutil.rmtree(E / "D8-s12", ignore_errors=True); put(E / "SHA256SUMS", "".join(l + "\n" for l in (E / "SHA256SUMS").read_text().splitlines() if "  D8-s12/" not in l))
again(); RAW.chmod(0o755); bad("404 raw folder others can read", 404, "root만 읽는", **R); RAW.chmod(0o700); bad("404 raw folder without manifest", 404, "", **{**R, "MANIFEST": "none"}); bad("404 manifest without raw folder", 404, "", **{**R, "ONSITE": "none"}); assert not (E / "D8-s12").exists()
out = good("404 raw files that prove nothing", 404, r"S12_RECORDED FAIL (?s:.*)S12_ITEM real-pitr-target-time-recovery FAIL", **R); doc = json.loads(next((E / "D8-s12").glob("*.json")).read_text())["items"]["real-pitr-target-time-recovery"]; print("RAW", doc.get("status"), doc.get("reason"), flush=True); assert "S12_ITEM database-recovery-drill-passed-with-targets" in (E / "D8-s12/result.txt").read_text()
# the mkdir of this system against the call the block uses, both started at the same moment
import threading, time
def both(make):
    twice = 0
    for i in range(300):
        d, gate, ok = f"/root/race{i}", threading.Barrier(2), []
        def one(): gate.wait(); ok.append(sp.run(make + [d], capture_output=True).returncode == 0)
        ts = [threading.Thread(target=one) for _ in "ab"]; [t.start() for t in ts]; [t.join() for t in ts]; twice += sum(ok) == 2; assert any(ok); os.rmdir(d)
    return twice
n = both([PY, "-I", "-c", "import os, sys; os.mkdir(sys.argv[1], 0o700)"]); print("MKDIR", sp.run(["mkdir", "--version"], capture_output=True, text=True).stdout.splitlines()[0], "both succeeded", both(["mkdir", "--"]), "of 300; os.mkdir", n, "of 300", flush=True); assert n == 0
# answers an empty database cannot give. Only the collector's answer is prepared; the block is the same
real = Path(PY + ".real"); Path(PY).rename(real); fake = f'''#!/bin/bash
for a; do [ "$a" != tools/collect_s12_acceptance_evidence.py ] || hit=1; done
[ -n "${{hit-}}" ] || exec -a {PY} {real} "$@"
printf '%s\\n' "$@" >/root/args; echo TOOL-SAID-THIS; echo TOOL-SAID-THIS >&2; while [ "$1" != --out-dir ]; do shift; done; . /root/say; exit $CODE
'''; put(PY, fake, 0o755)
def say(v, code, n=1): put("/root/say", f"CODE={code}\n" + "".join(f"echo '{{\"verdict\":\"{v}\",\"scope\":{{\"PASS\":[1]}}}}' > \"$2/s12-acceptance-{i}.json\"\n" for i in range(n)))
for v, code in (("PASS_MEASURED_PARTIAL", 0), ("NOT_OBSERVED", 3), ("PASS", 0)):
    again(); say(v, code); out = good("404 " + v, 404, f"S12_RECORDED {v} PASS=1 FAIL=0", **W); assert ("통과가 아닙니다" in out) == (v != "PASS"), out
again(); say("PASS", 0); good("404 with the raw folder", 404, "S12_ITEM real-pitr-target-time-recovery 없음", **R); asked = Path("/root/args").read_text().split("\n"); assert asked[asked.index("--on-site-evidence") + 1] == str(RAW) and asked[asked.index("--release-manifest") + 1] == "/root/manifest.json", asked
for label, v, code, n in (("declined", "x", 2, 0), ("verdict and exit differ", "PASS", 1, 1), ("no file", "x", 0, 0), ("two files", "PASS", 0, 2), ("unknown verdict", "GOOD", 0, 1)):
    again(); say(v, code, n); bad("404 " + label, 404, "수집하지 못했습니다", same=False, **W); assert (E / "D8-s12/result.txt").read_text().startswith(f"S12_NOT_COLLECTED\n도구의 종료값 {code}\n"); bad("404 again after " + label, 404, "이미 수집을 시작했습니다", **W); good("400 check after " + label, 400, "EVIDENCE_OK PC3", STEP="check", **N)
again(); say("PASS", 0); open("/root/say", "a").write("kill -9 0\n"); dead = shell.paste(ft.text("404", **W), limit=25); assert dead[0] is None and sorted(p.name for p in (E / "D8-s12").iterdir()) == ["s12-acceptance-0.json", "started.txt"], (dead, tree().keys()); print("OK 404 killed after its first file", flush=True)
say("PASS", 0); bad("404 again after it was killed", 404, "이미 수집을 시작했습니다", **W); bad("400 check after it was killed", 400, "목록과 다른 파일이 있습니다", STEP="check", **N)
again(); say("PASS_MEASURED_PARTIAL", 0); open("/root/say", "a").write("echo x >>/root/runs; sleep 8\n"); two = ft.Shell("bash", "--norc", "--noprofile", "-i"); two.paste(ft.text("T1", REPO=REPO, APPROVED_SHA=SHA, PRIVATE="/root/private")); seen = []
t = threading.Thread(target=lambda: seen.append(two.paste(ft.text("404", **W)))); t.start(); first = paste(404, **W); t.join(); got = sorted([first, seen[0]], key=lambda r: r[0] != 0)
assert got[0][0] == 0 and "S12_RECORDED PASS_MEASURED_PARTIAL" in got[0][1] and got[1][0] != 0 and "이미 수집을 시작했습니다" in got[1][1] and Path("/root/runs").read_text() == "x\n", got; passed.append("two"); print("OK 404 started twice at once, collected once", flush=True)
held = b"".join(p.read_bytes() for p in (E / "D8-s12").iterdir()); assert b"TOOL-SAID" not in held
good("400 check after the refusals", 400, "EVIDENCE_OK PC3", STEP="check", **N)
Path(PY).unlink(); real.rename(PY); good("256 close", 256, "INSTALL_DB_CLOSED", STEP="close", LEDGER="none", **DB); assert not Path("/run/sv-install-db").exists() and rows() == state
print("LINUX_TRIAL_DONE", len(passed), flush=True)
