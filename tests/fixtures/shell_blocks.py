"""Paste operator shell blocks into a real interactive bash and record what happens."""
import fcntl, hashlib, json, os, pathlib, pty, re, select, shutil, struct, subprocess, sys, termios, time

HERE = pathlib.Path(__file__).resolve().parent
T = pathlib.Path("/srv/shelltest"); t = str(T)
LOG = T / "calls"
D = json.loads((HERE / "blocks.json").read_text())
TOOL = b"import helper, os\nprint('ran', os.environ.get('PYTHONPATH'))\n"
DOC = b"text\n```bash\n( echo first $ENV_F $ENV_E; exit 0 )\n```\n```bash\n( echo second $ENV_F; exit 0 )\n```\n"
SUM = lambda b: hashlib.sha256(b).hexdigest()
B = {k: re.sub("OBSHASH|RESHASH|PREHASH|RECHASH", SUM(TOOL), v).replace("DOCHASH", SUM(DOC)) for k, v in D["blocks"].items()}
STUB = r'''#!/bin/bash
[ "$1 $2" = "-I -c" ] && exec /usr/bin/python3 "$@"
[ "$1" = - ] && exec /usr/bin/python3 "$@"
echo "$(basename "$0") $* | service=${PGSERVICE-} dsn=${INV_PROVISION_DSN:+given} path=${PYTHONPATH:+set} pg=$(compgen -e PG | sort | tr "\n" ,) b=${ENV_B-} a=${ENV_A-}" >> /srv/shelltest/calls
if [[ "$1" = */provision_storage_baseline.py ]]; then
  for m in register verify; do [[ " $* " != *" --$m "* ]] || step=$m; done
  [ ! -e /srv/shelltest/kill-$step ] || { rm /srv/shelltest/kill-$step; kill -9 $PPID; exit 9; }
  [ ! -e /srv/shelltest/refuse-$step ] || { cat /srv/shelltest/refuse-$step; exit 2; }
  [ -e /srv/shelltest/say-$step ] && { cat /srv/shelltest/say-$step; exit 0; }
  [ $step = register ] && printf '{"registration": "%064d", "ready": false}\n' 7 || printf '{"registration": "%064d", "ready": true}\n' 7
  exit 0
fi
[[ -s /srv/shelltest/fail && "$*" == *"$(cat /srv/shelltest/fail)"* ]] && { echo partial; exit 3; }
for ((i=1;i<=$#;i++)); do [ "${!i}" != --restore-report ] || { j=$((i+1)); echo report > "${!j}"; }; done
[[ " $* " == *" pc3_restore.py restore "* || " $* " == *"/pc3_restore.py restore "* ]] && { cat /srv/shelltest/answer; exit 0; }
echo '{"removedNodeId":"node2"}'
'''
GOOD = '{"revision":"rev1","pinConfirmed":true,"contentMatched":true,"manifestSha256":"mm","archiveSha256":"aa"}\n'
bad = []
SHA = "a" * 40
GIT = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL="/dev/null")
git = lambda d, *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True, env=GIT).stdout.strip()


def template():
    """A clean checkout for the restore tools; its commit is the approved one in every test."""
    global SHA
    d = pathlib.Path("/srv/shelltest-git"); shutil.rmtree(d, ignore_errors=True); (d/"tools").mkdir(parents=True)
    (d/"tools/pc3_restore.py").write_bytes(TOOL); (d/"tools/helper.py").write_text("a = 1\n"); (d/".gitignore").write_text("__pycache__/\nextra_*.py\n"); git(d, "init", "-q"); git(d, "add", "."); git(d, "commit", "-qm", "t"); SHA = git(d, "rev-parse", "HEAD")


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name, "" if ok else str(detail)[-900:], flush=True)
    if not ok: bad.append(name)


class Shell:
    def __init__(self, *setup, uid=0):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null", HOME="/root")
            for k in list(os.environ):
                if k.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG")): del os.environ[k]
            if uid: os.setgroups([]); os.setgid(uid); os.environ.update(HOME="/tmp", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*"); os.setuid(uid)
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        self.n = 0
        self.paste("bind 'set enable-bracketed-paste on'; umask 022")
        for s in setup: self.paste(fill(s))

    def paste(self, text, answer=None, limit=100, raw=False, early=""):
        """The number shown by the question is added to the answer unless raw; early is typed while the block already runs, a second before the question.
        Returns (code printed by the block or by the shell, output after the pasted text)."""
        self.n += 1; mark = f"END{self.n}"
        if early: text, n = re.subn(r"(?m)^((?:PGSERVICE=\S+ )?sure ')", r"sleep 1; \1", text); assert n == 1
        data = ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        tail = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode()
        answers = [answer] if isinstance(answer, str) else list(answer or []); pos = 0
        got, end, state = b"", time.time() + limit, "answer" if answers else "mark"
        if early: after, state = state, "early"
        while time.time() < end:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], 0.2)
            if w: data = data[os.write(self.fd, data[:512]):]
            if r:
                try: got += os.read(self.fd, 65536)
                except OSError: return None, "SHELL CLOSED"
            if not data and not r:
                if state == "early":
                    if b"\x1b[?2004l" in got: data, state = early.encode(), after  # the shell stopped reading; the block runs
                elif state == "answer":
                    q = re.search(rb"(?:RETYPE (\d{4}):|TYPE) $", got[pos:])
                    if q:
                        self.code = q[1].decode() if q[1] else None
                        data, pos = (answers.pop(0) + (f" {self.code}" if q[1] and not raw else "") + "\r").encode(), len(got); state = "answer" if answers else "mark"
                    elif re.search(rb"\nEXIT \d+", got): state = "mark"
                elif state == "mark": data, state = tail, "done"
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got[:m.start()].decode("utf-8", "replace")).replace("\r", "")
                e = re.findall(r"EXIT (\d+)", out)
                return int(e[-1]) if e else int(m[1]), out.split("\n)\n")[-1] if "\n)\n" in out else out
        return None, "TIMEOUT " + got[-400:].decode("utf-8", "replace")


def fill(key, **kw):
    s = B[key]
    for a, b in kw.pop("sub", []):
        assert a in s, (key, a); s = s.replace(a, b)
    for n, v in D["whole"].items(): s = s.replace(f"'<{n}>'", v)
    return re.sub(r"<(p\d+)>", lambda m: D["fill"].get(m[1], m[0]).replace("a"*40, SHA), s)


def result(out):
    """Lines printed by the command itself, without the echoed input."""
    return [l for l in out.splitlines() if l.strip() and not l.startswith("$ ") and "printf '" not in l]


def calls():
    x = LOG.read_text().strip().splitlines(); LOG.write_text(""); return x


def fresh():
    shutil.rmtree(T, ignore_errors=True)
    for d in "state batch/nodes proofs private root out obs dir live ws/working ws/objects ws/restore staging lan pre rec id normal/tools repo/tools repo/src repo/deploy/release repo/services/control-plane/src/inv f".split():
        (T / d).mkdir(parents=True)
    for f in "r1 r2 r3 r4 receipt manifest ca ac pc request dsn grant sig dbf apif checked reg roster p1 p2 on doc b r key rr svc pw".split(): (T / "f" / f).write_text("x")
    (T/"f/request").write_text('{"node":"node1"}'); (T/"f/doc").write_text('{"receipt":{"removedNodeId":"node2"}}'); (T/"id/approved").write_text("x")
    (T/"obs/observe.py").write_bytes(TOOL); shutil.copytree("/srv/shelltest-git", T/"restore"); (T/"pre/pre.py").write_bytes(TOOL); (T/"rec/records.py").write_bytes(TOOL); (T/"pre/README.md").write_bytes(DOC)
    for f in "ws/working/a ws/objects/b ws/restore/c".split(): (T / f).write_text("x")
    (T/"repo/services/control-plane/src/inv/__init__.py").write_text("a=1\n"); (T/"repo/src/psycopg.py").write_text(""); (T/"repo/src/cryptography.py").write_text("")
    (T/"repo/deploy/release/pc3-services.sh").write_text(
        'echo "services $1 tls=${INV_UPLOAD_TLS-unset} project=$INV_RELEASE_COMPOSE_PROJECT recreate=${INV_RECREATE_DATA-unset} four=${INV_RELEASE_LEGACY_FOUR-unset} sha=${INV_RELEASE_SOURCE_SHA-unset}" >> /srv/shelltest/calls\n'
        '[ "$1" = preflight ] && echo "INV_RECREATE_DATA=\'postgres minio\'"\nexit 0\n')
    pathlib.Path("/opt/app/venv/bin").mkdir(parents=True, exist_ok=True)
    for p in ("/opt/app/venv/bin/python", t+"/python", t+"/python2"): pathlib.Path(p).unlink(missing_ok=True); pathlib.Path(p).write_text(STUB); os.chmod(p, 0o755)
    (T/"folder/sub").mkdir(parents=True); (T/"folder/sub/data.bin").write_bytes(b"small file\n"); shutil.copy(HERE.parents[1]/"tools/provision_storage_baseline.py", T/"repo/tools/")
    LOG.write_text(""); (T/"answer").write_text(GOOD)
    env = "INV_RELEASE_COMPOSE_PROJECT=shelltest\nINV_MINIO_IMAGE=a\nINV_POSTGRES_VOLUME=b\nINV_MINIO_VOLUME=c\n"
    E = pathlib.Path("/etc/app/env"); E.mkdir(parents=True, exist_ok=True)
    (E/"previous.env").write_text(env + "INV_UPLOAD_TLS=1\nINV_WORKSPACE_BACKUP_DIR=/old\n"); (E/"first.env").write_text(env + "INV_UPLOAD_TLS=0\n"); (E/"current.env").write_text(env + "INV_UPLOAD_TLS=1\n")


CP = ["T0", "T1"]; RN = CP + ["T2", "41"]; ND = ["T0", "T4"]; GW = CP + ["T3"]
SETUP = {k: v for ks, v in (("00a 00b 00c 05 06 11c 51b 54b 55b 56b", ["T0"]), ("01 02 03 04 07 10b 11a 12e 54a 55a 56a 57b", CP), ("08 08a 08b 09", GW), ("10a 10c 12a 12b 12d 57a", ND),
         ("P 12c-1 12c-2 42 43 44 44r 45a 45b 46a-1 46a-2 46b 46c 46cx 47 48 49 50 51a 51c 52 53", RN)) for k in ks.split()}
ANSWER = {"07": "SENTINEL", "46b": "SENTINEL", "53": "SENTINEL", "42": "node2", "50": "node2", "05": "rev", "57b": ["SENTINEL", "nod_1"]}
SYSTEM = {"01", "02", "03", "04", "05", "06", "10c"}   # need a service; tested in their own parts


def part_values():
    missing = [k for k in B if k not in SETUP and k not in ("T0", "T1", "T2", "T3", "T4", "41")]
    check("every block is covered", not missing, missing)
    fresh(); sh = Shell(); shown = {}
    for k in ("T0", "T1", "T2", "41"): rc, out = sh.paste(fill(k)); check(f"{k} accepted", not [l for l in result(out)[-8:] if l.startswith("STOP")], out)
    for k in SETUP:
        if k in SYSTEM: continue
        fresh(); sh = Shell(*SETUP[k]); rc, out = sh.paste(fill(k), ANSWER.get(k)); c = calls()
        check(f"{k} runs with prepared values", rc == 0, (rc, out))
        check(f"{k} shows no secret", "SENTINEL" not in out, out)
        print("       ", (c or [out.strip().splitlines()[0] if out.strip() else ""])[-1][:330])
        rc2, left = sh.paste('echo "umask=$(umask) opts=$- left=${NODE-}${CHECKED-}${PGSERVICE-}${INV_PROVISION_DSN-}${REVOKE_NODE-}${DOCUMENT-}${ENV_A-}${ENV_E-}${EXTRA-}"')
        last = result(left)[-1]
        check(f"{k} leaves nothing behind", re.fullmatch(r"umask=0022 opts=[a-df-zA-Z]+ left=", last) is not None, last)


def part_crlf():
    print("== pasted with CRLF line ends: the tool must get the same arguments")
    same = lambda c: [re.sub(r"XXXX|\.[A-Za-z0-9]{6}/", "/", x) for x in c]
    for k in SETUP:
        if k in SYSTEM: continue
        got = []
        for text in (fill(k), fill(k).replace("\n", "\r\n")):
            fresh(); sh = SHELLS.setdefault("crlf" + "".join(SETUP[k]), None) or Shell(*SETUP[k]); SHELLS["crlf" + "".join(SETUP[k])] = sh
            rc, out = sh.paste(text, ANSWER.get(k)); got.append((rc, same(calls())))
        check(f"{k} CRLF", got[0] == got[1] and got[0][0] == 0, got)
    fresh(); sh = Shell(); [sh.paste(fill(k).replace("\n", "\r\n")) for k in RN]; rc, out = sh.paste(fill("46b"), "SENTINEL"); check("shared lines CRLF", rc == 0 and len(calls()) == 1, out)


def part_stops():
    print("== values not filled in: nothing may be called")
    for k in SETUP:
        fresh(); sh = Shell(*SETUP[k]); rc, out = sh.paste(B[k], ANSWER.get(k)); c = calls()
        if "<p" not in B[k]: continue
        check(f"{k} unedited", rc not in (0, None) and not c, (rc, c, out))
    print("== one placeholder left, the others correct")
    for k in SETUP:
        ps = sorted(set(re.findall(r"<p\d+>", B[k])))
        for p in ps:
            if len(ps) < 2: continue
            fresh(); sh = SHELLS.setdefault(tuple(SETUP[k]), None) or Shell(*SETUP[k]); SHELLS[tuple(SETUP[k])] = sh
            s = fill(k, sub=[(p, "<KEEP>")]).replace("<KEEP>", p); rc, out = sh.paste(s, ANSWER.get(k)); c = calls()
            check(f"{k} with {p} left", rc not in (0, None) and not c, (rc, c, out))


SHELLS = {}


def part_early():
    """Runs first: early typing must really reach a question, or the checks below would prove nothing."""
    fresh(); old = Shell(*RN); old.paste("sure() { local target=\"$2\" again; shift 3; read -r -p 'RETYPE ' again </dev/tty; [ \"$again\" = \"$target\" ] || return 2; \"$@\"; }")
    for k in ("42", "50"):
        rc, out = old.paste(fill(k), early="node2\r"); check(f"{k} the same early typing did run the former question", rc == 0 and len(calls()) == 1, out)
    keep = B["T0"].replace("while read -r -s -t 0.2 -N 4096 again </dev/tty; do :; done", ":"); assert keep != B["T0"]
    nodrain = Shell("T1", "T2", "41"); nodrain.paste(re.sub(r"<(p\d+)>", "", keep)); [nodrain.paste(fill(x)) for x in ("T1", "T2", "41")]
    rc, out = nodrain.paste(fill("42"), early="node2\r"); check("the number alone also stops early typing", rc == 2 and not calls(), out)


def part_terminal():
    print("== terminal without the shared lines")
    for k in SETUP:
        if k in ("01", "02", "03", "04"): pass
        fresh(); sh = SHELLS.setdefault("empty", None) or Shell(); SHELLS["empty"] = sh
        rc, out = sh.paste(fill(k)); c = calls(); check(f"{k} without T0", rc not in (0, None) and not c, (rc, c, out))
    print("== T0 only")
    for k, s in SETUP.items():
        if s == ["T0"]: continue
        fresh(); sh = SHELLS.setdefault("t0", None) or Shell("T0"); SHELLS["t0"] = sh
        rc, out = sh.paste(fill(k), ANSWER.get(k)); c = calls(); check(f"{k} with T0 only", rc not in (0, None) and not c, (rc, c, out))
    fresh(); sh = Shell("T0")
    for bad_value, why in ((t+"/none", "missing"), ("/tmp", "/tmp"), ("relative", "relative"), ("", "empty")):
        sh.paste(fill("T1")); rc, out = sh.paste(f"PRIVATE='{bad_value}'; ready PRIVATE; echo \"now=${{PRIVATE-gone}}\""); check(f"folder {why} is dropped", "now=gone" in out.splitlines()[-1] + out, out)
    (T/"link").symlink_to(T/"private"); rc, out = sh.paste(f"PRIVATE={t}/link; ready PRIVATE; echo \"now=${{PRIVATE-gone}}\""); check("linked folder is dropped", "now=gone" in out, out)
    rc, out = sh.paste("APPROVED_SHA=abc; ready APPROVED_SHA; echo \"now=${APPROVED_SHA-gone}\""); check("short SHA is dropped", "now=gone" in out, out)
    fresh(); sh = Shell(*RN); (T/"normal/tools/inv").mkdir(); (T/"normal/tools/inv/__init__.py").write_text("a=2\n")
    rc, out = sh.paste(fill("P")); check("another inv package is refused", rc == 1 and "GUARD_P_OK" not in out, out)


def part_confirm():
    fresh(); sh = Shell(*RN)
    for k, right in (("42", "node2"), ("50", "node2")):
        for a in ("node1", "", "node2 ", "y"):
            rc, out = sh.paste(fill(k), a); c = calls()
            check(f"{k} answer {a!r} stops", rc == 2 and not c, (rc, c, out))
        rc, out = sh.paste(fill(k), right); c = calls()
        check(f"{k} right answer runs once on node2", rc == 0 and len(c) == 1 and "node2" in out and "TARGET" in out and "WHY" in out, (rc, c, out))
        last = sh.code; seen = set()
        for a in ("node2", "", "node2 " + last, last, "node2 0000"):
            rc, out = sh.paste(fill(k), a, raw=True); c = calls(); seen.add(sh.code)
            if a.endswith(last) and sh.code == last: print("       same number drawn twice"); continue
            check(f"{k} answer without this question's number stops {['NUM' if w == last else w for w in a.split()]}", rc == 2 and not c, (rc, c, out))
        check(f"{k} the number changes", len(seen) > 1, seen)
        for name, early in (("the name", "node2\r"), ("the name and the last number", f"node2 {last}\r"), ("three names", "node2\rnode2\rnode2\r")):
            rc, out = sh.paste(fill(k), "", raw=True, early=early); c = calls(); check(f"{k} {name} typed before the question does not run it", rc == 2 and not c and re.search(r"RETYPE \d{4}: ", out), (rc, c, out))
        for name, early in (("a wrong line", "node1\r"), ("an unfinished line", "node1"), ("many lines", "x y z\r" * 40)):
            rc, out = sh.paste(fill(k), right, early=early); c = calls(); check(f"{k} right answer still works after {name}", rc == 0 and len(c) == 1, (rc, c, out))
    sh.paste("export NODE=node3 REVOKE_NODE=node3"); rc, out = sh.paste(fill("42"), "node3"); check("42 ignores a leftover node", rc == 2 and not calls(), out)
    (T/"f/doc").write_text("{}"); rc, out = sh.paste(fill("50"), "node2"); check("50 unreadable document stops", rc not in (0, None) and not calls(), out)
    for k in ("07", "46b", "53"):
        rc, out = sh.paste(fill(k), ""); check(f"{k} empty DSN stops", rc == 2 and not calls(), out)
        rc, out = sh.paste(fill(k), "SENTINEL"); c = calls(); check(f"{k} DSN reaches only the tool", rc == 0 and "dsn=given" in c[-1] and "SENTINEL" not in out + str(c), (out, c))
    rc, out = sh.paste("history | grep -c 'SENTINE[L]'; env | grep -c 'SENTINE[L]'"); check("DSN not in history or environment", result(out)[-2:] == ["0", "0"], out)


def part_order():
    files = lambda: sorted(p.relative_to(T/"private").as_posix() for p in (T/"private").rglob("*") if p.is_file())
    fresh(); sh = Shell(*RN)
    rc, out = sh.paste(fill("46a-1")); made = re.search(r"SAVED (/\S+checked.json)", out); check("46a-1 saves", rc == 0 and made, out)
    use = lambda node, path=None: fill("46a-2").replace("NODE='node1'", f"NODE='{node}'").replace(t+"/f/checked", path or made[1])
    for n in ("node1", "node2", "node3", "node2"):
        rc, out = sh.paste(use(n)); c = calls(); check(f"46a-2 {n}", rc == 0 and f"--node {n} " in c[-1] and f"/{n}.permit" in out, (out, c))
    check("four permits in four folders", len({f.split("/")[0] for f in files() if f.endswith(".permit")}) == 4, files())
    check("saved files are private", all((T/"private"/f).stat().st_mode & 0o77 == 0 for f in files()), files())
    (T/"fail").write_text("--nonce"); rc, out = sh.paste(fill("46a-1")); check("46a-1 failure keeps no usable file", rc == 3 and "SAVED" not in out and any(f.endswith("checked.json.failed") for f in files()), (rc, out, files()))
    (T/"fail").write_text("--node "); rc, out = sh.paste(use("node4")); check("46a-2 failure keeps no permit", rc == 3 and not any(f.endswith("node4.permit") for f in files()), files()); (T/"fail").write_text(""); calls()
    rc, out = sh.paste(use("node1", t+"/none/checked.json")); check("missing proof stops", rc == 2 and not calls(), out)
    rc, out = sh.paste(use("../x")); check("node with a slash stops", rc == 2 and not calls(), out)
    rc, out = sh.paste(fill("44")); a = T/"dir/approval.json"; check("44 has no trailing newline", rc == 0 and a.read_bytes() == b'{"removedNodeId":"node2"}' and "NODE node2" in out, out)
    (T/"dir/signatures.json").write_text("s"); a.write_text("old"); rc, out = sh.paste(fill("44")); check("44 again keeps the old file", rc not in (0, None) and a.read_text() == "old", out)
    rc, out = sh.paste(fill("44r")); check("44r moves both", rc == 0 and not list((T/"dir").iterdir()) and sum("old-approval" in f for f in files()) == 2, (out, files()))
    calls(); rc, out = sh.paste(fill("44", sub=[("EXTRA=('", "EXTRA=(--previous-archive '/x y' '")]).replace("'/x y' )", "'/x y')")); print("       44 with an option:", calls()[-1][:260], rc)
    (T/"fail").write_text("--inspect"); sh.paste(fill("44r")); rc, out = sh.paste(fill("44")); check("44 failure writes nothing", rc not in (0, None) and not a.exists(), out); (T/"fail").write_text("")
    calls(); rc, out = sh.paste(fill("48").replace("'" + t + "/f/r4'\n", "")); check("48 with three nodes", rc == 0 and calls()[-1].count("--finalized-receipt") == 3, out)
    sh.paste(fill("51a")); c51 = calls(); sh.paste(fill("52")); c52 = calls(); check("restore python only in 51a", c51[-1].startswith("python2 ") and "service=src" in c51[-1] and "path= " in c51[-1] and c52[-1].startswith("python ") and "service= " in c52[-1], (c51, c52))
    (T/"restore/tools/pc3_restore.py").write_text("changed"); rc, out = sh.paste(fill("51a")); check("changed restore tool stops", rc == 2 and not calls(), out)
    for k, base in (("51a", RN), ("51b", ["T0"])):
        fresh(); sh = Shell(*base); R = T/"restore"; rc, out = sh.paste(fill(k)); check(f"{k} runs from the approved checkout", rc == 0 and len(calls()) == 1, out)
        (R/"tools/json.py").write_text(""); rc, out = sh.paste(fill(k)); check(f"{k} added file stops", rc == 2 and "STOP" in out and not calls(), out); (R/"tools/json.py").unlink()
        git(R, "commit", "-q", "--allow-empty", "-m", "other"); rc, out = sh.paste(fill(k)); check(f"{k} another commit stops", rc == 2 and "STOP" in out and not calls(), out); git(R, "reset", "-q", "--hard", SHA)
        shutil.move(R/".git", T/"moved"); rc, out = sh.paste(fill(k)); check(f"{k} plain folder stops", rc == 2 and "STOP" in out and not calls(), out); shutil.move(T/"moved", R/".git")
        rc, out = sh.paste(fill(k)); check(f"{k} works again", rc == 0 and len(calls()) == 1, out)
        git(R, "config", "status.showUntrackedFiles", "no")
        for f in ("extra.py", "sub/extra.py", "extra_ignored.py", "__pycache__/helper.pyc"):
            x = R/"tools"/f; x.parent.mkdir(exist_ok=True); x.write_text("a = 2\n"); rc, out = sh.paste(fill(k)); check(f"{k} untracked files hidden by config, {f} stops", rc == 2 and "STOP" in out and not calls(), out); x.unlink(); x.parent.name == "tools" or x.parent.rmdir()
        for flag in ("assume-unchanged", "skip-worktree"):
            git(R, "update-index", "--" + flag, "tools/helper.py"); (R/"tools/helper.py").write_text("a = 3\n"); rc, out = sh.paste(fill(k)); check(f"{k} changed file marked {flag} stops", rc == 2 and "STOP" in out and not calls(), out)
            git(R, "update-index", "--no-" + flag, "tools/helper.py"); git(R, "checkout", "--", "tools")
        (T/"python2").write_text('#!/bin/bash\nexec /usr/bin/python3 "$@"\n'); sh.paste("export PYTHONPATH=/srv/shelltest/normal")
        for n in ("first", "second"):
            rc, out = sh.paste(fill(k)); text = out + "".join(p.read_text() for p in (T/"private").rglob("result.json")); check(f"{k} real python, {n} run", rc == 0 and "ran None" in text and not list(R.rglob("__pycache__")), out)
        subprocess.run(["/usr/bin/python3", "tools/pc3_restore.py"], cwd=R, check=True, capture_output=True, env={"PATH": os.environ["PATH"]}); rc, out = sh.paste(fill(k)); check(f"{k} cache left by a run outside the block stops", bool(list(R.rglob("__pycache__"))) and rc == 2 and "STOP" in out, out)
    fresh(); sh = Shell(*RN); shutil.rmtree(T/"repo"); shutil.copytree(T/"restore", T/"repo"); shutil.copytree(T/"restore", T/"repo/inner"); (T/"link2").symlink_to(T/"repo")
    for where in ("repo", "repo/inner", "link2"):
        rc, out = sh.paste(fill("51a").replace(t+"/restore", f"{t}/{where}")); check(f"51a from {where} stops", rc == 2 and "STOP" in out and not calls(), out)
    fresh(); sh = Shell(*CP); shutil.rmtree(T/"ws/objects"); rc, out = sh.paste(fill("12e")); check("12e missing folder fails", rc not in (0, None), out)
    (T/"ws/objects").mkdir(); rc, out = sh.paste(fill("12e")); check("12e again makes three", rc == 0 and len(re.findall(r"[0-9a-f]{64}  ", out)) == 3, out)
    fresh(); sh = Shell("T0"); rc, out = sh.paste(fill("00c")); c = calls(); check("00c gives values only to the tool", rc == 0 and "service=src" in c[-1] and "b=src" in c[-1], (out, c))
    rc, out = sh.paste("env | grep -E '^(PG|ENV_|INV_)' ; echo done"); check("00c leaves no connection setting", result(out)[-1] == "done" and not [l for l in result(out) if re.match("(PG|ENV_|INV_)", l)], out)
    rc, out = sh.paste(fill("00c", sub=[("OWNER='", "OWNER='' #")])); check("00c without an owner", rc == 0, out)
    for code in (1, 2):
        (T/"python2").write_text(f"#!/bin/bash\necho RESULT\nexit {code}\n"); rc, out = sh.paste(fill("00c")); check(f"00c passes code {code}", rc == code and "RESULT" in out, out)
    (T/"id/approved").unlink(); rc, out = sh.paste(fill("00c")); check("00c without the approved file stops", rc == 2 and "RESULT" not in out, out)
    rc, out = sh.paste(fill("00a")); check("00a runs the first command of the document", rc == 0 and f"first first {t}/id" in out, out)
    rc, out = sh.paste(fill("00b")); check("00b runs the second", rc == 0 and "second second" in out, out)


def part_backup():
    print("== backup and isolated restore for each stage")
    names = {n: v for n, v in D["fill"].items()}
    X = {"54a": "backup --directory {o}/new --revision 0074_device_withdrawal", "55a": "backup --directory {o}/new --revision 0090_renewal_survivors --expect-renewal no-ledger",
         "56a": "backup --directory {o}/new --revision 0090_renewal_survivors --expect-renewal extended --ledger-owner o1 --approval {t}/f/grant --signature {t}/f/sig",
         "54b": "restore --directory {o}/copy --image sha256:{b} --manifest-sha256 h1", "55b": "restore --directory {o}/copy --image sha256:{b} --manifest-sha256 h1 --expect-renewal no-ledger",
         "56b": "restore --directory {o}/copy --image sha256:{b} --manifest-sha256 h1 --expect-renewal extended --ledger-owner o1 --restore-report {o}/report.json"}
    noowner = lambda k: re.sub(r"OWNER='[^']*'", "OWNER=''", fill(k)) if k[:2] != "56" else fill(k)
    for k, want in X.items():
        fresh(); sh = Shell(*SETUP[k]); sh.paste("export PGHOST=other PGHOSTADDR=192.0.2.1 PGOPTIONS=x PYTHONPATH=/srv/shelltest/normal"); want = "tools/pc3_restore.py " + want.format(o=t+"/out", t=t, b="b"*64)
        if k[-1] == "b": sh.paste("unset PGHOST PGHOSTADDR PGOPTIONS")
        for owner, text in (("", noowner(k)),) + ((("o1", fill(k)),) if k[:2] != "56" else ()):
            rc, out = sh.paste(text); c = calls(); w = want + (" --ledger-owner o1" if owner else "")
            check(f"{k} exact arguments, owner {owner or 'as fixed'}", rc == 0 and len(c) == 1 and c[0].startswith("python2 " + w + " | ") and "path= " in c[0], (rc, c, out))
            if k[-1] == "a": check(f"{k} only the three given connection settings", "service=src" in c[0] and "pg=PGPASSFILE,PGSERVICE,PGSERVICEFILE, " in c[0], c)
            else: check(f"{k} saves the output unchanged and shows both hashes", "RESTORE_OK rev1 manifestSha256=mm archiveSha256=aa" in out and [p.read_text() for p in (T/"private").rglob("result.json")][-1:] == [GOOD], out)
            if k == "56b": check("56b shows the hash of the report", SUM(b"report\n") in out, out)
        rc, out = sh.paste('echo "left=${PGSERVICE-}${PGSERVICEFILE-} ${PYTHONDONTWRITEBYTECODE-}"'); check(f"{k} leaves no setting", result(out)[-1].strip() == "left=", out)
        (T/"fail").write_text("pc3_restore.py"); rc, out = sh.paste(fill(k)); check(f"{k} tool failure is passed on", rc == 3 and "RESTORE_OK" not in out and "SAVED" not in out, (rc, out)); (T/"fail").write_text(""); calls()
        if k[-1] == "b":
            for bad_answer in (GOOD.replace('"pinConfirmed":true', '"pinConfirmed":false'), GOOD.replace('"contentMatched":true', '"contentMatched":false'), "{}\n"):
                (T/"answer").write_text(bad_answer); rc, out = sh.paste(fill(k)); check(f"{k} unconfirmed result stops", rc not in (0, None) and "RESTORE_OK" not in out and "STOP" in out, (rc, out))
            calls()
        for f, what in (("restore/tools/extra.py", "added file"), ("restore/tools/pc3_restore.py", "changed tool")):
            old = (T/f).read_bytes() if (T/f).exists() else None; (T/f).write_text("a = 9\n"); rc, out = sh.paste(fill(k)); check(f"{k} {what} stops", rc == 2 and "STOP" in out and not calls(), out)
            (T/f).unlink() if old is None else (T/f).write_bytes(old)
        os.chown(T/"restore", 65534, 65534); sh.paste("export SUDO_UID=65534 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'"); rc, out = sh.paste(fill(k)); check(f"{k} folder of another account stops", rc == 2 and "STOP" in out and not calls(), out)
        os.chown(T/"restore", 0, 0); os.chown(T/"restore/tools/pc3_restore.py", 65534, 65534); rc, out = sh.paste(fill(k)); check(f"{k} tool of another account stops", rc == 2 and "STOP" in out and not calls(), out)
    for k in ("55a", "55b"):
        fresh(); sh = Shell(*SETUP[k])
        for m in ("extended", "", "No-ledger", "0074"):
            rc, out = sh.paste(fill(k).replace("MODE='no-ledger'", f"MODE='{m}'")); check(f"{k} mode {m!r} stops", rc == 2 and "STOP" in out and not calls(), out)
        rc, out = sh.paste(noowner(k).replace("MODE='no-ledger'", "MODE='migration-only'")); check(f"{k} migration-only without an operator stops", rc == 2 and not calls(), out)
        rc, out = sh.paste(fill(k).replace("MODE='no-ledger'", "MODE='migration-only'")); c = calls(); check(f"{k} migration-only with an operator", rc == 0 and "--expect-renewal migration-only --ledger-owner o1" in c[-1], (rc, c, out))
    print("== an ordinary account"); fresh(); LOG.chmod(0o666); own = 65534
    for d in ("restore", "private"): subprocess.run(["chown", "-R", f"{own}:{own}", str(T/d)], check=True)
    pc = Shell(*CP, uid=own); server = Shell("T0", uid=own)
    rc, out = pc.paste("id -u"); check("the shell is the ordinary account", "65534" in out, out)
    rc, out = pc.paste(fill("56a")); check("56a outside root stops", rc == 2 and "STOP" in out and not calls(), out)
    for k, sh in (("54a", pc), ("55a", pc), ("51a", pc), ("54b", server), ("55b", server)):
        rc, out = sh.paste(fill(k)); check(f"{k} works for the owner of the folder", rc == 0 and len(calls()) == 1, out)
    subprocess.run(["chown", "-R", "0:0", str(T/"restore")], check=True)
    for k, sh in (("54a", pc), ("51a", pc), ("54b", server)):
        rc, out = sh.paste(fill(k)); check(f"{k} folder of root stops the ordinary account", rc == 2 and "STOP" in out and not calls(), out)


def part_storage():
    print("== first expectation of one contributed file")
    F = T/"folder/sub/data.bin"; fresh(); sh = Shell(*ND)
    def node(text=None): return sh.paste(text or fill("57a"))
    for size in (0, 1, 1048576):
        F.write_bytes(b"x" * size); rc, out = node(); check(f"57a {size} bytes", rc == 0 and f"BYTES='{size}' SHA256='{SUM(b'x' * size)}'" in out and "node1" in out, out)
    F.write_bytes(b"x" * 1048577); rc, out = node(); check("57a one byte over 1 MiB stops", rc == 2 and "STOP" in out and "SHA256='" not in "\n".join(result(out)[-3:]), out)
    F.write_bytes(b"small file\n")
    for name, path in (("with a space", "sub/a b.bin"), ("with a dollar", "sub/$HOME.bin"), ("starting with a dash", "-x")):
        (T/"folder"/path).write_bytes(b"q"); rc, out = node(fill("57a").replace("sub/data.bin", path)); check(f"57a name {name}", rc == 0 and SUM(b"q") in out, out)
    (T/"folder/link").symlink_to(F); (T/"folder/dir").symlink_to(T/"folder/sub"); os.link(F, T/"folder/hard"); (T/"flink").symlink_to(T/"folder")
    for path in ("link", "dir/data.bin", "hard", "sub", "none", "sub/../sub/data.bin", "../f/pw", "/srv/shelltest/f/pw", "sub//data.bin"):
        rc, out = node(fill("57a").replace("sub/data.bin", path)); check(f"57a {path} stops", rc == 2 and "STOP" in out and not re.search("SHA256='[0-9a-f]{64}", out), out)
    (T/"folder/hard").unlink()
    for folder in ("/srv/shelltest/flink", "/srv/shelltest/folder/", "folder", "/srv/shelltest/none"):
        rc, out = node(fill("57a").replace("'/srv/shelltest/folder'", f"'{folder}'")); check(f"57a folder {folder} stops", rc == 2 and "STOP" in out, out)
    sh.paste("sha256sum() { command sha256sum; echo more >> /srv/shelltest/folder/sub/data.bin; }"); rc, out = node(); check("57a file changed meanwhile stops", rc == 2 and "STOP" in out and not re.search("SHA256='[0-9a-f]{64}", out), out)
    fresh(); sh = Shell(*CP); ok = ANSWER["57b"]; reg = "0" * 63 + "7"
    want = f"python {t}/repo/tools/provision_storage_baseline.py --tenant u1 --project prj_1 --run run_1 --node nod_1 --contribution stc_1 --root {t}/folder --root-version 3 --location dtl_1 --version 1 --path sub/data.bin --size 11 --sha256 {'d' * 64} --reason first sample "
    end = [f"--register | service= dsn=given", f"--verify {reg} --ca {t}/f/ca --cert {t}/f/ac --key {t}/f/key | service= dsn=given"]
    def pc(answer=ok, sub=(), **kw):
        text = fill("57b")
        for a, b in sub: assert a in text, a; text = text.replace(a, b)
        rc, out = sh.paste(text, answer, **kw); return rc, out, calls()
    rc, out, c = pc(); check("57b exact arguments, register then verify", rc == 0 and len(c) == 2 and all(x.startswith(want + e) for x, e in zip(c, end)) and "BASELINE_OK dtl_1 11 " + "d" * 64 in out and "SENTINEL" not in out + str(c), (rc, c, out))
    rc, out = sh.paste("history | grep -c 'SENTINE[L]'; env | grep -c 'SENTINE[L]'; type -t baseline || echo gone"); check("57b leaves neither the DSN nor its function", result(out)[-3:] == ["0", "0", "gone"], out)
    for v in ("1048577", "", "-1", "01", "1e3", "11 ", "0x10", "99999999999999999999"): rc, out, c = pc(sub=[("BYTES='11'", f"BYTES='{v}'")]); check(f"57b size {v!r} stops before any question", rc == 2 and not c and "TYPE" not in "\n".join(result(out)[-4:]), (rc, c, out))
    for v in ("0", "1048576"): rc, out, c = pc(sub=[("BYTES='11'", f"BYTES='{v}'")]); check(f"57b size {v} is accepted", rc == 0 and f"--size {v} " in c[0], (rc, c, out))
    for a, b in (("SHA256='" + "d" * 64, "SHA256='" + "D" * 64), ("SHA256='" + "d" * 64, "SHA256='" + "d" * 63), ("ROOT_VERSION='3'", "ROOT_VERSION='0'"), ("LOCATION_VERSION='1'", "LOCATION_VERSION='v1'"), ("/f/key'", "/f/none'"), ("REASON='first sample'", "REASON=''")):
        rc, out, c = pc(sub=[(a, b)]); check(f"57b {b[:24]} stops", rc == 2 and not c, (rc, c, out))
    for a in (["", "nod_1"], ["SENTINEL", "nod_2"], ["SENTINEL", ""], ["SENTINEL", "dtl_1"]): rc, out, c = pc(a); check(f"57b answers {['DSN' if x == 'SENTINEL' else x for x in a]} stop", rc == 2 and not c and "SENTINEL" not in out, (rc, c, out))
    rc, out, c = pc(raw=True); check("57b name without the number stops", rc == 2 and not c, (rc, c, out))
    rc, out, c = pc(["SENTINEL\rnod_1\rnod_1", "nod_1"], raw=True); check("57b lines pasted together with the DSN do not answer the question", rc == 2 and not c, (rc, c, out))
    (T/"refuse-register").write_text('{"refused": "LOCATION_CHANGED"}\n'); rc, out, c = pc(); check("57b refused registration never verifies", rc == 2 and len(c) == 1 and "LOCATION_CHANGED" in out and "BASELINE_OK dtl" not in out, (rc, c, out))
    (T/"refuse-register").write_text('{"refused": "BASELINE_ALREADY_SET"}\n'); rc, out, c = pc(); check("57b already confirmed stops with its own sentence", rc == 2 and len(c) == 1 and "BASELINE_ALREADY_SET\"}\ntext" in out, (rc, c, out)); (T/"refuse-register").unlink()
    (T/"refuse-verify").write_text('{"refused": "SAMPLE_MISMATCH"}\n'); rc, out, c = pc(); check("57b mismatch is not a success", rc == 2 and len(c) == 2 and "SAMPLE_MISMATCH" in out and "BASELINE_OK dtl" not in out, (rc, c, out)); (T/"refuse-verify").unlink()
    for step, n in (("register", 1), ("verify", 2)):
        (T/f"kill-{step}").write_text(""); rc, out, c = pc(); check(f"57b killed during {step}", rc not in (0, None) and len(c) == n and "BASELINE_OK dtl" not in out, (rc, c, out))
        rc, out, c = pc(); check(f"57b the same block again finishes after {step}", rc == 0 and len(c) == 2 and "BASELINE_OK dtl_1" in out, (rc, c, out))
    for text in ('{"registration": "x", "ready": false}\n', '{"registration": "' + reg + '", "ready": true}\n', "\n"): (T/"say-register").write_text(text); rc, out, c = pc(); check("57b unexpected registration answer stops", rc == 2 and len(c) == 1, (rc, c, out))
    (T/"say-register").unlink(); (T/"say-verify").write_text('{"registration": "x", "ready": false}\n'); rc, out, c = pc(); check("57b unexpected verify answer stops", rc == 2 and "BASELINE_OK dtl" not in out, (rc, c, out)); (T/"say-verify").unlink()


def part_real():
    """The real tool from a separate checkout: imports, options and no cache, up to its own first refusal."""
    subprocess.run(["systemctl", "start", "postgresql"], check=True)
    subprocess.run(["sudo", "-u", "postgres", "psql", "-qc", "CREATE ROLE root SUPERUSER LOGIN"], check=True, cwd="/")
    fresh(); R = T/"restore"; shutil.rmtree(R)
    subprocess.run(["git", "-c", "safe.directory=*", "clone", "-q", "--depth=1", "file://" + os.environ["SOURCE_REPO"], str(R)], check=True)
    global SHA; SHA = git(R, "rev-parse", "HEAD"); real = SUM((R/"tools/pc3_restore.py").read_bytes()); print("tool", real)
    (T/"python2").write_text('#!/bin/bash\nexec /srv/realpy/bin/python "$@"\n'); (T/"out").chmod(0o700); (T/"out/copy").mkdir(mode=0o700); (T/"out/copy/manifest.json").write_text("{}"); (T/"out/copy/manifest.json").chmod(0o600)
    for f in ("grant", "sig"): (T/"f"/f).chmod(0o600)
    (T/"f/svc").write_text("[src]\ndbname=postgres\nhost=/var/run/postgresql\nuser=root\n"); (T/"f/pw").write_text(""); (T/"f/pw").chmod(0o600)
    for k in ("54a", "55a", "56a", "51a", "54b", "55b", "56b", "51b"):
        sh = Shell(*(CP if k[-1] == "a" else ["T0"])); sh.paste("export PGSERVICEFILE=/srv/shelltest/f/svc" if k == "51a" else ":")
        for n in (1, 2):
            rc, out = sh.paste(fill(k).replace(SUM(TOOL), real)); line = [l for l in result(out) if "Stopped" in l]
            check(f"{k} real tool, run {n}, reaches its own check", rc == 2 and line and "usage:" not in out and "ModuleNotFound" not in out and not list(R.rglob("__pycache__")), (rc, out)); print("       ", line)


def part_env():
    print("== environment files with invented secrets")
    pathlib.Path("/usr/local/bin/curl").write_text(STUB); os.chmod("/usr/local/bin/curl", 0o755)
    cases = {"space": "DB_PASSWORD=SENTINEL with-space\n", "word": "DB_PASSWORD=x SENTINEL\n", "quote": "DB_PASSWORD='SENTINEL\nX=1\n", "dquote": 'DB_PASSWORD="SENTINEL\nX=1\n', "paren": "DB_PASSWORD=SENTINEL(1\n", "unset": "DB_PASSWORD=${SENTINEL_X}\n", "divide": "DB_PASSWORD=$((SENTINEL/0))\n", "semicolon": "DB_PASSWORD=a;SENTINEL\n"}
    for name, line in cases.items():
        fresh()
        for f in ("previous.env", "current.env"):
            with open("/etc/app/env/" + f, "a") as g: g.write(line)
        for k in ("01", "02", "04"):
            sh = SHELLS.setdefault("cp", None) or Shell(*CP); SHELLS["cp"] = sh
            rc, out = sh.paste(fill(k)); check(f"{k} env {name}: stops without the value", rc not in (0, None) and "STOP" in out and "SENTINEL" not in out and not calls(), (rc, out))
    print("== environment file that changes the values of the block")
    for k, names in (("01", "RECEIPT MANIFEST RECREATE REPO APPROVED_SHA"), ("02", "WANT_TLS REPO APPROVED_SHA"), ("04", "RECEIPT IMAGE REPO APPROVED_SHA")):
        for n in names.split():
            for form in (f"{n}=SENTINEL", f"export {n}=SENTINEL", f"unset {n}"):
                fresh()
                for f in ("previous.env", "current.env"):
                    with open("/etc/app/env/" + f, "a") as g: g.write(form + "\n")
                sh = SHELLS["cp"]; rc, out = sh.paste(fill(k)); check(f"{k} env {form.replace('SENTINEL', 'x')}: stops with the fixed text", rc not in (0, None) and "STOP" in out and "SENTINEL" not in out and not calls(), (rc, out))
    for line in ("WANT_TLS=0\nINV_UPLOAD_TLS=0\n", "INV_UPLOAD_TLS=SENTINEL\n", "INV_UPLOAD_TLS=\n", "unset INV_UPLOAD_TLS\n"):
        fresh()
        with open("/etc/app/env/current.env", "a") as g: g.write(line)
        rc, out = SHELLS["cp"].paste(fill("02")); check(f"02 {line.split()[-1].replace('SENTINEL', 'x')} stops, value not shown", rc not in (0, None) and "STOP" in out and "SENTINEL" not in out, (rc, out))
    fresh(); H = "b" * 64
    for k, n, good, values in (("01", "RECREATE", "postgres minio", ("", "minio postgres", "postgres  minio", "None", "observer", "postgres minio ", "SENTINEL")), ("04", "IMAGE", "sha256:" + H, ("", H, "sha256:" + H[1:], "sha256:" + H + "b", "sha256:" + H.upper(), "postgres:16", "sha256:SENTINEL"))):
        for v in values:
            text = fill(k); assert f"{n}='{good}'" in text
            rc, out = SHELLS["cp"].paste(text.replace(f"{n}='{good}'", f"{n}='{v}'")); shown = "\n".join(l for l in result(out) if l.startswith("STOP")); check(f"{k} {n} {v[:20]!r} is refused before the file is read", rc == 2 and n in shown and "SENTINEL" not in shown and not calls(), (rc, out))
    for v in ("none", "postgres", "minio"):
        rc, out = SHELLS["cp"].paste(fill("01").replace("RECREATE='postgres minio'", f"RECREATE='{v}'")); check(f"01 RECREATE {v} is accepted and compared with the preflight list", rc == 2 and [x.split()[1] for x in calls()] == ["preflight"], (rc, out))
        s = T/"repo/deploy/release/pc3-services.sh"; old = s.read_text(); s.write_text(old.replace("INV_RECREATE_DATA=\'postgres minio\'", "Data recreation not required." if v == "none" else f"INV_RECREATE_DATA=\'{v}\'"))
        assert s.read_text() != old
        rc, out = SHELLS["cp"].paste(fill("01").replace("RECREATE='postgres minio'", f"RECREATE='{v}'")); c = calls(); check(f"01 RECREATE {v} rolls back when it matches", rc == 0 and len(c) == 3 and ("recreate=unset" if v == "none" else f"recreate={v} ") in c[1], (rc, out, c)); s.write_text(old)
    for v in ("2", "", "01", "1 ", "SENTINEL"):
        rc, out = SHELLS["cp"].paste(fill("02").replace("WANT_TLS='1'", f"WANT_TLS='{v}'")); shown = "\n".join(l for l in result(out) if l.startswith("STOP")); check(f"02 expected value {v!r} is refused", rc == 2 and shown and "SENTINEL" not in shown, (rc, out))
    fresh(); sh = Shell(*CP); rc, out = sh.paste(fill("01")); c = calls(); print("\n".join("        " + x for x in c))
    check("01 order and settings", rc == 0 and [x.split()[1] for x in c] == ["preflight", "rollback", "ps"] and "tls=0" in c[1] and "recreate=postgres minio" in c[1] and "four=1" in c[1] and "four=unset" in c[2], (rc, out))
    rc, out = sh.paste(fill("01").replace("RECREATE='postgres minio'", "RECREATE='none'")); c = calls(); check("01 wrong list never rolls back", rc == 2 and [x.split()[1] for x in c] == ["preflight"], (rc, c))
    rc, out = sh.paste("env | grep -c -E 'INV_(RELEASE|UPLOAD|MINIO)'"); check("01 leaves no release setting", result(out)[-1] == "0", out)
    (T/"repo/docker-compose.prod.yml").write_text('services:\n  observer:\n    image: busybox\n    container_name: saintvision-observer\n    command: ["sleep","900"]\n    healthcheck: {test: ["CMD","true"], interval: 1s, retries: 3}\n')
    subprocess.run(["docker", "compose", "--project-name", "shelltest", "-f", t+"/repo/docker-compose.prod.yml", "create"], check=True, capture_output=True)
    U = ("sv-alarm-check", "sv-upload-writer", "sv-upload-maintain")
    for u in U:
        for ext, body in (("service", "[Service]\nType=oneshot\nExecStart=/bin/true\n"), ("timer", "[Timer]\nOnCalendar=daily\n[Install]\nWantedBy=timers.target\n")): pathlib.Path(f"/etc/systemd/system/{u}.{ext}").write_text(body)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    on = lambda: [subprocess.run(["systemctl", "is-active", u + ".timer"], capture_output=True, text=True).stdout.strip() for u in U]
    rc, out = sh.paste(fill("02").replace("WANT_TLS='1'", "WANT_TLS='0'")); check("02 wrong stage stops", rc == 2 and on()[0] == "inactive", (rc, out, on()))
    rc, out = sh.paste(fill("02").replace("WANT_TLS='1'", "WANT_TLS='0'").replace("current.env", "first.env")); check("02 first stage shows upload timers off", rc == 0 and on() == ["active", "inactive", "inactive"] and "sv-upload-writer.timer: inactive" in out, (rc, out, on()))
    rc, out = sh.paste(fill("02")); check("02 later stage", rc == 0 and on() == ["active"] * 3, (rc, out, on()))
    subprocess.run(["systemctl", "disable", "--now"] + [u + ".timer" for u in U], capture_output=True)
    st = T/"staging"; (st/"maintain.sh").write_text("#!/bin/sh\n"); (st/"proof.conf").write_text("d /run/sv-proof 0700 root root -\n")
    rc, out = sh.paste(fill("03")); check("03 missing files stop", rc == 2, (rc, out))
    for u in U[1:]:
        for ext in ("service", "timer"): shutil.copy(f"/etc/systemd/system/{u}.{ext}", st)
    for n in ("03", "03 again"): rc, out = sh.paste(fill("03")); check(n + " finishes", rc == 0 and on()[1:] == ["active"] * 2 and "2 timers listed" in out, (rc, out, on()))
    rc, out = sh.paste(fill("04")); check("04 without a database fails", rc not in (0, None) and "services recover-data" in calls()[-1], (rc, out))
    subprocess.run(["docker", "run", "-d", "--name", "saintvision-postgres", "-e", "POSTGRES_PASSWORD=x", "-e", "POSTGRES_DB=saintvision", "postgres:16-alpine"], check=True, capture_output=True)
    for _ in range(60):
        if subprocess.run(["docker", "exec", "saintvision-postgres", "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "saintvision", "-c", "select 1"], capture_output=True).returncode == 0: break
        time.sleep(1)
    rc, out = sh.paste(fill("04")); c = calls(); check("04 correct values", rc == 0 and "sha=" + SHA in c[0] and "accepting connections" in out and "live" in c[-1], (rc, out, c))


def part_gateway():
    fresh(); shutil.copy(os.environ["SOURCE_REPO"] + "/tools/role_gateway_apply.py", T/"repo/tools/")
    pathlib.Path("/opt/app/venv/bin/python").unlink(); os.symlink("/usr/bin/python3", "/opt/app/venv/bin/python")
    for k in ("08", "08a", "08b", "09"):
        sh = Shell(*GW); rc, out = sh.paste(fill(k)); check(f"{k} passes the manager check", rc not in (0, None) and "set INV_GATEWAY_MANAGER" not in out and "unrecognized" not in out and "usage" not in out, out); print("       ", " | ".join(result(out)[-3:])[:300])
        sh.paste("unset INV_GATEWAY_IPV4"); rc, out = sh.paste(fill(k)); check(f"{k} without an address stops", rc not in (0, None) and "INV_GATEWAY_IPV4" in out, out)


def part_db():
    subprocess.run(["systemctl", "start", "postgresql"], check=True)
    q = lambda s: subprocess.run(["sudo", "-u", "postgres", "psql", "-qAtc", s], check=True, capture_output=True, text=True, cwd="/").stdout.strip()
    print("server", q("SHOW server_version_num"))
    q("CREATE ROLE root SUPERUSER LOGIN"); q("CREATE DATABASE srcdb"); q("CREATE DATABASE revdb")
    pathlib.Path("/root/.pg_service.conf").write_text("".join(f"[{s}]\ndbname={d}\nhost=/var/run/postgresql\nuser=root\n" for s, d in (("src", "srcdb"), ("rev", "revdb"), ("rev2", "srcdb"))))
    ext = lambda: [subprocess.run(["psql", "-qAt", "-d", d, "-c", "SELECT count(*) FROM pg_extension WHERE extname='pg_walinspect'"], capture_output=True, text=True).stdout.strip() for d in ("srcdb", "revdb")]
    fresh(); sh = Shell("T0")
    rc, out = sh.paste(fill("06")); check("06 before", rc == 1, out)
    rc, out = sh.paste(fill("05").replace("REVIEW='rev'", "REVIEW='rev2'"), "srcdb"); check("05 same database stops", rc == 2 and ext() == ["0", "0"], out)
    rc, out = sh.paste(fill("05").replace("REVIEW='rev'", "REVIEW='src'").replace("SOURCE='src'", "SOURCE='rev'"), "revdb"); check("05 swapped names stop at the question", rc == 2 and ext() == ["0", "0"], out)
    rc, out = sh.paste(fill("05"), "", raw=True, early="revdb\r"); check("05 name typed before the question does not install", rc == 2 and ext() == ["0", "0"], out)
    rc, out = sh.paste(fill("05"), "revdb", raw=True); check("05 name without the number does not install", rc == 2 and ext() == ["0", "0"], out)
    rc, out = sh.paste(fill("05"), "revdb"); check("05 installs in the review database only", rc == 0 and ext() == ["0", "1"], (out, ext()))
    rc, out = sh.paste(fill("06")); check("06 after", rc == 0 and "READY" in out, out)
    rc, out = sh.paste(fill("05"), "revdb"); check("05 again fails without harm", rc not in (0, None) and ext() == ["0", "1"], out)
    rc, out = sh.paste('echo "S=${PGSERVICE-gone}"'); check("no service left", "S=gone" in out, out)


if __name__ == "__main__":
    assert os.geteuid() == 0 and os.environ.get("DISPOSABLE") == "1"
    print(subprocess.run(["bash", "--version"], capture_output=True, text=True).stdout.splitlines()[0])
    template()
    for part in sys.argv[1:]: print("=====", part, flush=True); globals()["part_" + part]()
    print("failed:", bad); sys.exit(bool(bad))
