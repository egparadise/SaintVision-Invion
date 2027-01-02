"""Batch closing by four after a departure (NB-48), on the departure test of another branch.
python loss48.py <blocks.json>   run once inside that checked-out tree: it changes three places and adds the two blocks.
The five nodes finish one by one; the fifth then stops for good before the batch is closed."""
import json
from pathlib import Path
import sys

BODY = '''

def close_by_four(linux, cycle):
    """NB-41b and NB-48 as written. The installer's connection is read from the three files NB-256 leaves; nothing is typed."""
    assert os.getenv("GITHUB_ACTIONS") == "true" and os.geteuid() == 0
    r, central = linux.r, cycle.field_proofs
    journal = linux.state/"leaf-rotation-batch.json"
    before = journal.read_bytes()
    assert json.loads(before)["phase"] == "switched"
    from pg_founding_handover import BLOCKS, clean
    import shlex
    access = psycopg.conninfo.conninfo_to_dict(r.owner)
    proofs = [central/(s+".json") for s in ("node1","node2","node3","node4")]

    home = Path("/run/sv-install-db")
    assert access["user"] == "postgres" and access["dbname"] == "saintvision" and not home.exists()

    def place(word=access["password"]):  # NB-256 itself is tested elsewhere
        home.mkdir(mode=0o700, exist_ok=True)
        r.put(home/"service.conf", b"")
        r.put(home/"pass", f"127.0.0.1:5432:saintvision:postgres:{access['password']}\\n".encode())
        r.put(home/"login", f"postgres\\n{word}\\n".encode())

    def paste(receipts):
        raw = "".join((BLOCKS/("NB-"+n+".bash")).read_text() for n in ("T0now","T1now","41b","48"))
        data = dict(linux.svc.args, GONE=linux.ids["node5"])
        import re
        raw = re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python|)'",
                     lambda m: m[1]+"="+shlex.quote(str(data[m[1]])) if m[1] in data else m[0], raw)
        for n, path in enumerate(receipts, 1):
            blank = f"'<남은 노드 {n} 영수증>'"
            assert raw.count(blank) == 1
            raw = raw.replace(blank, shlex.quote(str(path)))
        script = linux.svc.base/"step-48"
        r.put(script, raw.encode())
        env = dict(clean(), NORMAL=str(cycle.pilot.parents[1]), STATE=str(cycle.state), BUNDLE=str(cycle.bundle),
                   DIR=str(cycle.departure_commits), REG=str(linux.revocations))
        child = pexpect.spawn("/bin/bash", [str(script)], env=env, encoding="utf8", timeout=195, echo=False)
        out = ""
        try:
            child.expect(pexpect.EOF)
            out += child.before
        except (pexpect.EOF, pexpect.TIMEOUT):
            raise RuntimeError("NB48 did not end") from None
        finally:
            child.close(force=True)
        assert access["password"] not in out and "Installation password" not in out and "Installation user" not in out
        return child.exitstatus, out

    code, out = paste(proofs)
    assert code and "INSTALL_LOGIN_OK" not in out and "STEP=open" in "".join(out.split("\\r\\n")) and journal.read_bytes() == before, out[-800:]
    print("NB48_CLOSED_LOGIN_REFUSED", code, flush=True)
    place("0"*64)
    code, out = paste(proofs)
    assert code and "INSTALL_LOGIN_OK" not in out and "STOPPED_NODE" not in out and journal.read_bytes() == before, out[-800:]
    print("NB48_OTHER_LOGIN_REFUSED", code, flush=True)
    place()
    code, out = paste([*proofs[:3], central/"missing.json"])
    assert code and "missing.json" in out and journal.read_bytes() == before
    print("NB48_MISSING_RECEIPT_REFUSED", code, flush=True)
    for label, receipts in (("TWICE", [*proofs[:3], proofs[0]]), ("GONE_NODE", [*proofs[:3], central/"node5.json"])):
        code, out = paste(receipts)
        assert code and "finalized" not in out.replace("finalized-receipt", "") and "Recovery ledger closed" not in out and journal.read_bytes() == before, label
        print("NB48_REFUSED", label, code, flush=True)
    code, out = paste(proofs)
    lines = [x.strip() for x in out.splitlines() if "WARNING" in x or "Recovery ledger" in x or "Error" in x or "failed" in x]
    # Keys were not carried between PCs here, so there is no exchange ledger to close. The page says: the product's own closing stands, only the recovery waits.
    hold = ["STOP: owner recovery not confirmed (FileNotFoundError)", "WARNING: RECOVERY ON HOLD. Keep all original ledger files."]
    if code or lines[-2:] != hold or "Recovery ledger closed" in out or json.loads(journal.read_bytes())["phase"] != "finalized":
        raise RuntimeError("NB48", code, json.loads(journal.read_bytes())["phase"], lines[-5:])
    assert "finalized" in out and "INSTALL_LOGIN_OK" in out
    for name in ("service.conf", "pass", "login"):
        (home/name).unlink()
    home.rmdir()
    print("NB48_FINALIZED_BY_FOUR_OK", flush=True)
    print("NB48_RECOVERY_ON_HOLD without an exchange ledger; closing one is not tested here", flush=True)
'''


# The pilot names only the kind of a refusal. This prints the product's own file and line of it, never a value or a message.
LINES = '''import re
import runpy
import sys
from pathlib import Path

target = Path(sys.argv[1]).resolve(strict=True)
assert target.name == "lan_pilot.py"
sys.argv = [str(target), *sys.argv[2:]]
sys.path[0] = str(target.parent)
watch = sys.monitoring
watch.use_tool_id(watch.DEBUGGER_ID, "lines")


def handled(code, offset, error):
    if code.co_filename == str(target) and code.co_name == "main":
        tb = error.__traceback__
        while tb:
            path = Path(tb.tb_frame.f_code.co_filename)
            if path.parent.name in ("tools", "lan") and re.fullmatch(r"[a-z_][a-z_0-9]*[.]py", path.name):
                print(f"worker-frame {path.name}:{tb.tb_lineno}", file=sys.stderr)
            tb = tb.tb_next


watch.register_callback(watch.DEBUGGER_ID, watch.events.EXCEPTION_HANDLED, handled)
watch.set_events(watch.DEBUGGER_ID, watch.events.EXCEPTION_HANDLED)
runpy.run_path(str(target), run_name="__main__")
'''


def change(name, *pairs):
    path = Path("tests") / name
    text = path.read_text(encoding="utf-8")
    for old, new in pairs:
        assert text.count(old) == 1, (name, text.count(old), old[:60])
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8", newline="\n")


def main():
    blocks = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["blocks"]
    for name in ("NB-T0", "NB-T1"):  # the pages of today, beside the ones the rest of that test uses
        (Path("tests/founding_blocks") / (name + "now.bash")).write_text(blocks[name]["text"], encoding="utf-8", newline="\n")
    for name in ("NB-41b", "NB-48"):
        (Path("tests/founding_blocks") / (name + ".bash")).write_text(blocks[name]["text"], encoding="utf-8", newline="\n")
    change("field_first.py", ('        linux.svc.block(144,**args,PROOFS=central/"proofs")\n', '        cycle.field_proofs=central/"proofs"\n'))
    (Path("tests") / "pilot_lines.py").write_text(LINES, encoding="utf-8", newline="\n")
    change("five_fleet_regular_cycle.py", ("    result = fleet_child.run(stage, argv, check=False,\n", '    if Path(program).name == "lan_pilot.py":\n        argv.insert(1, str(Path(__file__).with_name("pilot_lines.py")))\n    result = fleet_child.run(stage, argv, check=False,\n'))
    path = Path("tests/loss_window.py")
    text = path.read_text(encoding="utf-8")
    head, tail = text.split("def after_close(linux, cycle):\n")
    # The window that runs out was seen in the other run; here only the departure itself.
    first, rest = tail.split("    start = time.monotonic()\n")
    _, rest = rest.split('    print("API_WINDOW_TIMEOUT_CLOSED", flush=True)\n')
    tail = first + rest
    for old, new in (("    with psycopg.connect(r.owner) as db:\n        assert db.execute(\"\"\"SELECT count(*) FROM inv.renewal_departures JOIN",
                      "    close_by_four(linux, cycle)\n    with psycopg.connect(r.owner) as db:\n        assert db.execute(\"\"\"SELECT count(*) FROM inv.renewal_departures JOIN"),
                     ('    print("FOUR_AFTER_API_STOP_OK", flush=True)\n', '    print("FOUR_AFTER_API_STOP_OK", flush=True)\n    sys.stdout.flush()\n    os._exit(0)  # what follows belongs to the other run\n')):
        assert tail.count(old) == 1, old[:60]
        tail = tail.replace(old, new)
    path.write_text(head.rstrip("\n") + "\n" + BODY + "\n\ndef after_close(linux, cycle):\n" + tail, encoding="utf-8", newline="\n")
    compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
    main()
