"""Parts that need no machine: what counts as an official block, and what the allow list may say."""
import copy, importlib.util, json, unittest
from pathlib import Path
from unittest import mock
import footprint
from footprint import Blocks, Refused, Window, absent, blocks_in, carry, check_allow, choices, compare, empties, excuses, managed, place, places, plain_hosts, read_all, settings, sha, shown

DOC = """### NB-1
```bash
start() { set -e; }
```
### NB-2
```bash
( start || exit
OUT='<새 폴더의 절대 경로>'
KEY=''
SHA={{C19_COMMIT}}
[ 1 -lt 2 ] && mkdir -m 0700 -- "$OUT"
cat <<'PY' >"$OUT/a"
x<y>z
PY
python <PC3 폴더>/tool.py
)
```
"""
T, B = blocks_in(DOC)
GOOD = B.replace("'<새 폴더의 절대 경로>'", "/srv/new").replace("KEY=''", "KEY='a b'").replace("{{C19_COMMIT}}", "ab12").replace("<PC3 폴더>", "/srv/x")


class Official(unittest.TestCase):
    def setUp(self):
        self.b = Blocks({sha(T): "d#1", sha(B): "d#2"})
        self.b.add("T0.1", T)
        self.b.add("2.1", B)

    def test_filled_blanks_are_official(self):
        for text in (GOOD, T + "\n" + GOOD, "set -e\n" + T + GOOD.rstrip("\n"), (T + GOOD).replace("\n", "\r\n")):
            self.assertEqual(self.b.read(text)[-1][0], "2.1")

    def test_two_originals_in_one_shell(self):
        """Some field blocks share variables, so both are pasted one after the other."""
        second = "( start || exit\necho second\n)\n"
        self.b.known[sha(second)] = "d#3"
        self.b.add("3.1", second)
        self.assertIsNone(self.b.read(T + "\n" + GOOD + second))      # only where the list says so
        self.b.joined = {("2.1", "3.1")}
        self.assertEqual([x for x, _ in self.b.read(T + "\n" + GOOD + second)], ["T0.1", "2.1", "3.1"])
        self.assertIsNone(self.b.read(T + "\n" + second + GOOD))
        self.assertIsNone(self.b.read(T + "\n" + GOOD + "export A=1\n" + second))

    def test_one_other_character_is_not(self):
        for bad in (GOOD.replace("0700", "0755"), GOOD + "chmod 600 /etc/x\n", "export A=1\n" + GOOD, "mkdir /srv/new\n" + T + GOOD,
                    GOOD.replace("/srv/new", "$(id)"), GOOD.replace("/srv/new", "/srv/new; id"), GOOD.replace("/srv/new", "'a'\"'\"'b'"),
                    GOOD.replace("'a b'", "a b"), GOOD.replace("x<y>z", "x<q>z"), GOOD.replace("KEY='a b'\n", ""), GOOD.replace("ab12", "a`id`"),
                    GOOD[:-3], T, ""):
            self.assertIsNone(self.b.read(bad), bad)

    def test_a_working_variable_is_not_a_blank(self):
        text = "PLAN=''\n  CARD='' SHA=''\numask 077; SLOT=''\nSTATE=''\nfor i in 1; do STATE=x; done\nLINE=''\nIFS= read -r LINE </dev/tty\necho \"$PLAN\"\nfor p in repo \"$SHA\" ${CARD}; do :; done\nread -r x <\"$PLAN\"\nEACH=''\nfor EACH in 1; do :; done\n"
        self.assertEqual(empties(text), {"PLAN", "CARD", "SHA"})
        b = Blocks({sha(text): "d#1"})
        b.add("4.1", text)
        self.assertEqual(b.read(text.replace("PLAN=''", "PLAN=/a/b"))[0][1][0], (("PLAN", "PLAN=''"), "/a/b"))
        for name in ("SLOT", "STATE", "LINE"):
            self.assertIsNone(b.read(text.replace(name + "=''", name + "='node1'")), name)

    def test_only_document_text_can_be_registered(self):
        with self.assertRaises(Refused):
            self.b.add("3.1", B.replace("0700", "0755"))

    def test_standin_must_be_listed(self):
        text = "echo standin\n"
        row = dict(block="2", template=sha(text), category="virtual-pc", reason="PC5 is a Linux stand-in")
        b = Blocks({}, [row])
        b.add("2.1", text)
        self.assertEqual(b.read(text)[0][0], "2.1~")


class Allow(unittest.TestCase):
    base = dict(format="sv-rehearsal-allow/2", channels="0" * 64, noise=[], services=[], standins=[], recipes=[], reaches=[], joined=[], allow=[])
    row = dict(id="a", machine="pc2", kind="file", what="/etc/ssh/ssh_host_*", change=["made"], category="virtual-pc", reason="the trial PC needs its own key")

    def refuse(self, field, **change):
        doc = copy.deepcopy(self.base)
        doc[field] = [dict(self.row, **change) if field == "allow" else change]
        with self.assertRaises(Refused, msg=str(change)):
            check_allow(doc)

    def test_entry(self):
        check_allow(dict(self.base, allow=[self.row]))

    def test_hosted(self):
        """Only what the hosted machine held before the first block may stay unused."""
        row = dict(self.row, id="h", machine="pc3", kind="package", what="nginx:amd64", change=["changed"], stage="machines", category="virtual-pc", hosted=True)
        check_allow(dict(self.base, allow=[row]))
        for key, value in (("stage", "S3"), ("machine", "pc2"), ("category", "human-stand-in"), ("kind", "container"), ("hosted", False)):
            with self.assertRaises(Refused):
                check_allow(dict(self.base, allow=[dict(row, **{key: value})]))

    def test_refused(self):
        for bad in (dict(what="/etc/*"), dict(what="/*"), dict(what="/root/*"), dict(what="/etc/saintvision/a"), dict(what="/etc/sa*"), dict(what="/etc/../root/x/y"),
                    dict(what="/opt/saintvision/repo/x"), dict(what="/root/sv-tools/x"), dict(what="/etc/ssh*/x"), dict(reason="ok"), dict(category="field-gap"), dict(machine="*"),
                    dict(change=[]), dict(change=["*"]), dict(kind="other"), dict(kind="env", what="*"), dict(extra=1),
                    dict(kind="action", what="explore.py:subprocess.Popen"), dict(kind="action", what="explore.py:*:subprocess.Popen"), dict(kind="volume", what="[0-9a-f]*"), dict(kind="container-file", what="/etc/x")):
            self.refuse("allow", **bad)
        for bad in ("/etc", "/root", "/var/lib", "/run", "/", "/var/log*", "/var/lib/saintvision", "/run/sv-install-db", "/var/lib/docker", "/run/systemd", "/run/systemd/system", "/var/lib/systemd", "/var/lib/dpkg", "/home/runner/work"):
            self.refuse("noise", path=bad, reason="long enough reason")
        self.refuse("services", machine="pc3", kind="file", what="/etc/saintvision/x/y", running="container:api", reason="long enough reason")
        self.refuse("services", machine="pc3", kind="file", what="/var/*", running="container:api", reason="long enough reason")
        at = dict(kind="file", what="{FAR}/{NAME}", change=["made"])
        check_allow(dict(self.base, reaches=[dict(block="1.1", machine="pc4", places=[at], reason="long enough reason")]))
        for machine, places in (("pc9", [at]), ("pc4", []), ("pc4", [dict(at, what="/srv/*")]), ("pc4", [dict(at, what="*")]), ("pc4", [dict(at, what="{FAR}/**")]), ("pc4", [dict(at, what="{FAR}/../x")]),
                                ("pc4", [dict(at, change=["mode"])]), ("pc4", [dict(at, kind="process", what="*")])):
            self.refuse("reaches", block="1.1", machine=machine, places=places, reason="long enough reason")
        box = dict(kind="container", machine="pc3", what="old", runs=dict(image="i", command=["sleep"], network="none"))
        check_allow(dict(self.base, allow=[dict(self.row, **box)]))
        for bad in (dict(what="old*"), dict(machine="pc2"), dict(change=["made", "started"]), dict(runs=dict(image="i", command=[], network="none"))):
            self.refuse("allow", **(box | bad))
        self.refuse("allow", kind="container", machine="pc3", what="old")
        self.refuse("allow", change=["mode"])
        self.refuse("allow", change=["made"], final=dict(mode="755"))
        check_allow(dict(self.base, allow=[dict(self.row, change=["mode"], final=dict(mode="755"))]))
        self.refuse("joined", blocks=["1.1"], reason="long enough reason")
        doc = dict(self.base, allow=[self.row, self.row])
        self.assertRaises(Refused, check_allow, doc)


class Reach(unittest.TestCase):
    def test_places(self):
        rows = [dict(block="1.1", machine="pc4", places=[dict(kind="file", what="{<PC4의 폴더>}/base/{NAME}.part*", change=["made"])], reason="")]
        found = lambda top, name: [("1.1", [(("blank", "<PC4의 폴더>"), top), (("NAME", "NAME='<이름>'"), name)])]
        w = Window("pc3", places(rows, found("/srv/a", "'b.tar'")), "1.1")
        for name, what, change, good in (("pc3", "/anything", "mode", True), ("pc4", "/srv/a/base/b.tar.partial", "made", True), ("pc4", "/srv/a/base/b.tar.partial", "mode", False), ("pc4", "/srv/a/base/bxtar.partial", "made", False),
                                         ("pc4", "/srv/a/base/b.tar.part/x", "made", False), ("pc4", "/srv/a/base/other", "made", False), ("pc5", "/srv/a/base/b.tar.partial", "made", False)):
            self.assertEqual(w.owns(name, "file", what, (change,)), good, (name, what, change))
        # A star a person typed is a letter, and an empty blank names nothing.
        self.assertFalse(Window("pc3", places(rows, found("/srv/*", "b")), "1.1").owns("pc4", "file", "/srv/a/base/b.part", ("made",)))
        self.assertEqual([places(rows, found(*v)) for v in (("", "b"), ("/srv/..", "b"))], [[], []])


class Differences(unittest.TestCase):
    def test_names(self):
        f = lambda *a: dict(zip("abcdefg", a))
        d, x = ("d", "700", "0", "0", "1", "1", "1", "2", "9", ""), ("f", "600", "0", "0", "5", "1", "1", "1", "8", "")
        one = lambda a, b: list(compare(dict(files=a, rest={}), dict(files=b, rest={})))
        self.assertEqual(one({"/a": x}, {"/a": x[:6] + ("2",) + x[7:]}), [("file", "/a", ("touched",))])
        self.assertEqual(one({"/a": x}, {"/a": ("f", "644") + x[2:6] + ("2",) + x[7:]}), [("file", "/a", ("mode",))])
        self.assertEqual(one({"/d": d}, {"/d": d[:4] + ("3", "3", "3", "3", "9", "")}), [])
        self.assertEqual(one({"/d": d}, {}), [("file", "/d", ("removed",))])
        up, down = "i m true false t1", "i m false false t1"
        two = lambda a, b: [c for _, _, c in compare(dict(files={}, rest={("container", "c"): a}), dict(files={}, rest={("container", "c"): b}))]
        self.assertEqual((two(up, down), two(down, up), two(up, "j m true false t2")), ([("stopped",)], [("started",)], [("replaced",)]))


    def test_folder_access_list(self):
        d = ("d", "700", "0", "0", "1", "1", "1", "2", "9", "", "")
        self.assertEqual(list(compare(dict(files={"/d": d}, rest={}), dict(files={"/d": d[:6] + ("2",) + d[7:10] + ("ab",)}, rest={}))), [("file", "/d", ("xattr",))])

    def test_containers(self):
        f = ("f", "600", "0", "0", "5", "1", "1", "1", "8", "", "")
        state = lambda value, held, **rest: dict(files={}, rest={("container", "c"): value, **{(k.replace("_", "-"), "c:stopped"): v for k, v in rest.items()}}, held=held)
        up = "i m true false t1 s"
        names = lambda a, b: [x[:2] + x[2] for x in compare(a, b)]
        self.assertEqual(names(state(up, {"c": {"/a": f}}), state(up, {"c": {"/a": f[:5] + ("2", "2") + f[7:]}})), [("container-file", "c:/a", "written")])
        self.assertEqual(names(state(up, {"c": {"/a": f}}), state("j" + up[1:], {"c": {}})), [("container", "c", "replaced")])
        self.assertEqual(names(state(up, {}), state(up[:-1] + "u", {})), [("container", "c", "changed")])
        off = "i m false false t1 s"
        self.assertEqual(names(state(off, {}, container_file="1"), state(off, {}, container_file="2")), [("container-file", "c:stopped", "changed")])
        self.assertEqual(names(state(up, {}), state(off, {}, container_file="2")), [("container", "c", "stopped")])

    def test_engine_off_keeps_what_was_there(self):
        on = dict(files={}, rest={("unit", "container engine"): "on", ("volume", "v"): "", ("network", "firewall rules"): "1"}, held={"c": {}})
        off = dict(files={}, rest={("unit", "container engine"): "off", ("network", "firewall rules"): "2"}, held={})
        carry(on, off)
        self.assertEqual([x[:2] for x in compare(on, off)], [("network", "firewall rules"), ("unit", "container engine")])
        again = dict(files={}, rest={("unit", "container engine"): "on", ("network", "firewall rules"): "2"}, held={"c": {}})
        carry(off, again)
        self.assertIn(("volume", "v", ("removed",)), list(compare(off, again)))


    def test_only_a_package_s_own(self):
        f, l = ("f",) + ("",) * 10, lambda to: ("l",) + ("",) * 8 + (to, "")
        before = {"/usr/share/pg/a.7.gz": f, "/etc/alternatives/a.7.gz": l("/usr/share/pg/a.7.gz"), "/usr/share/man/a.7.gz": l("/etc/alternatives/a.7.gz"), "/usr/x": f, "/usr/other": l("/usr/share/pg/a.7.gz")}
        after = {"/usr/lib/p": ("d",) + ("",) * 10, "/usr/lib/p/m.py": f}
        ok = excuses(before, after, {"/usr/lib/p", "/usr/lib/p/m.py"}, {"/usr/share/pg/a.7.gz"})
        for path in list(before)[:3]:
            self.assertTrue(ok(path, ("removed",)), path)
        for path, change in (("/usr/x", ("removed",)), ("/usr/other", ("removed",)), ("/usr/share/pg/a.7.gz", ("made",)), ("/usr/lib/p/__pycache__/n.cpython-314.pyc", ("made",)), ("/usr/lib/p/new", ("made",))):
            self.assertFalse(ok(path, change), path)
        for path in ("/usr/lib/p/__pycache__", "/usr/lib/p/__pycache__/m.cpython-314.pyc", "/usr/lib/p/m.py"):
            self.assertTrue(ok(path, ("made",)), path)

    def test_a_link_in_a_large_folder_reaches_its_package(self):
        link = lambda to: ("l", "777", "0", "0", "1", "1", "1", "1", "1", to, "")
        page, chosen = "/usr/share/man/man1/a.1.gz", "/etc/alternatives/a.1.gz"
        state = {chosen: link("/usr/share/pg/man/a.1.gz"), "/etc/other": link("/usr/share/pg/man/a.1.gz")}
        owned = {"/usr/share/pg/man/a.1.gz"}
        self.assertFalse(excuses({}, {page: link(chosen)}, set(owned), set())(page, ("made",)))
        self.assertTrue(excuses({}, choices(state) | {page: link(chosen)}, set(owned), set())(page, ("made",)))
        for to in ("/etc/alternatives/b.1.gz", "/etc/other"):
            self.assertFalse(excuses({}, choices(state) | {page: link(to)}, set(owned), set())(page, ("made",)), to)


class Final(unittest.TestCase):
    def test_every_final_value_counts_also_the_one_that_did_not_change(self):
        row = next(r for r in json.loads((Path(__file__).resolve().parent / "rehearsal-allow.json").read_bytes())["allow"] if r["id"] == "opt-acl")
        good = dict(dict.fromkeys(footprint.FIELDS, "0"), **row["final"])
        def judge(change, **now):
            g = object.__new__(footprint.Guard)
            g.doc, g.used, g.stage_name, out = dict(allow=[row], services=[]), set(), "machines", []
            g.violation = lambda *a: out.append(a)
            files = {"/opt": tuple(dict(good, **now)[k] for k in footprint.FIELDS)}
            return g.judge("file", "pc3", "/opt", change, files=files), len(out)
        for change in (["mode"], ["xattr"], ["mode", "xattr"]):
            self.assertEqual(judge(change), (True, 0))
            self.assertEqual(judge(change, xattr="left"), (False, 1))
            self.assertEqual(judge(change, mode="777"), (False, 1))


class Lists(unittest.TestCase):
    def test_both_lists_hold_and_the_second_only_adds(self):
        here = Path(__file__).resolve().parent
        spec = importlib.util.spec_from_file_location("make_s04", here / "guard/make_s04.py")
        make = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make)
        common, s04 = (json.loads((here / n).read_bytes()) for n in ("rehearsal-allow.json", "rehearsal-allow-s04.json"))
        self.assertEqual(s04, make.build(common))
        for doc in (common, s04):
            check_allow(doc)
        self.assertEqual(s04["allow"][:len(common["allow"])], common["allow"])
        self.assertTrue(all(r["id"].startswith("s04-") for r in s04["allow"][len(common["allow"]):]))


class Reading(unittest.TestCase):
    def test_a_container_without_a_server_is_waited_for_once(self):
        """Five of them once cost 160 seconds at every reading."""
        box = lambda at: {"Id": "a" * 64, "Name": "/x", "Image": "sha256:1", "State": {"Running": True, "Paused": False, "StartedAt": at, "Pid": 7}, "Config": {"Image": "postgres:16", "Env": ["PGDATA=/d"]}, "HostConfig": {}, "Mounts": [], "NetworkSettings": {"Networks": {}}}
        m, asked, state = footprint.Machine("pc3", [], []), [], {"at": "1", "rc": 7}
        class P:
            stdout = b"role\ta\tb\n"
            def __init__(self):
                self.returncode = state["rc"]
        def ask(*a, **k):
            asked.append(1)
            return P()
        m.run = lambda *a, **k: json.dumps([box(state["at"])]).encode() if a[:2] == ("docker", "inspect") else b"a\n" if a[:2] == ("docker", "ps") else b""
        m.walk = lambda job, limit=120: b"f\t644\t0\t0\t1\t1\t1\t1\t1\t\t/proc/7/root/a\0"
        def read():
            asked.clear()
            out = {}
            with mock.patch.object(footprint.subprocess, "run", ask), mock.patch.object(footprint.time, "sleep", lambda s: None):
                m.engine(out)
            return len(asked), sorted(k[1] for k in out if k[0] == "db-role")
        self.assertEqual(read(), (5, ["x/server:"]))
        self.assertEqual(read(), (1, ["x/server:"]))
        state["rc"] = 0          # a server that starts there later is still read
        self.assertEqual(read(), (1, ["x/a"]))
        state.update(at="2", rc=9)
        self.assertEqual(read(), (30, ["x/unreadable"]))
        self.assertEqual(read(), (1, ["x/unreadable"]))

    def test_own_reading_is_marked(self):
        """The guard's own reading threads are never taken for the trial's work. Once they were, and a run waited for itself."""
        m, seen = footprint.Machine("pc3", [], []), []
        m.walk = lambda job, limit=120: seen.append(getattr(footprint.LOCAL, "quiet", False)) or b""
        m.files(only=[["a"], ["b"], ["c"]])
        self.assertEqual(seen, [True] * 3)
        self.assertFalse(getattr(footprint.LOCAL, "quiet", False))

    def test_engine_files(self):
        f = lambda size="5", kind="f", target="": (kind, "644", "root", "root", size, "1", "1", "1", "1", target, "")
        ask = lambda what, entry, text="": footprint.engine_wrote(what, entry, text, "pc9", {"nameserver 192.0.2.53", "search lan"})
        for what, entry, text in (("/.dockerenv", f("0"), ""), ("/etc/mtab", f(kind="l", target="/proc/mounts"), ""), ("/etc/hostname", f(), "pc9\n"),
                                  ("/etc/resolv.conf", f(), "# x\nnameserver 127.0.0.11\noptions edns0\n"), ("/etc/resolv.conf", f(), "search lan\nnameserver 192.0.2.53\n")):
            self.assertTrue(ask(what, entry, text), what)
        for what, entry, text in (("/.dockerenv", f("1"), "x"), ("/etc/mtab", f(), ""), ("/etc/hostname", f(), "other\n"), ("/etc/resolv.conf", f(), "nameserver 192.0.2.99\n")):
            self.assertFalse(ask(what, entry, text), what)

    def test_partial_walk(self):
        read_all("find: '/proc/9/fd': No such file or directory\n", "pc1")
        for bad in ("find: '/root': Permission denied\n", "find: '/a': No such file or directory\nfind: '/b': Input/output error\n", "find: unknown\n"):
            self.assertRaises(Refused, read_all, bad, "pc1")

    def test_missing_container(self):
        self.assertTrue(absent("Error: No such object: ab\nerror: no such object: cd\n"))
        for bad in ("", "Cannot connect to the Docker daemon\n", "No such object: ab\npermission denied\n"):
            self.assertFalse(absent(bad), bad)

    def test_whole_words(self):
        for value, text, good in (("12", "number 123", False), ("12", "number 12.", True), ("/root/a", "/root/a/b", False), ("/root/a", "폴더 /root/a 를", True), ("ab", "SHA=ab", True), ("GO", "GONE", False), ("1.2", "1.2.3", False)):
            self.assertEqual(shown(value, text), good, (value, text))

    def test_places(self):
        a, b = "a" * 64, "b" * 64
        self.assertEqual(place("0::/system.slice/docker-%s.scope/system.slice/x.service\n" % a, {a: "pc1"}), ("pc1", None, "/system.slice/x.service"))
        self.assertEqual(place("0::/system.slice/docker-%s.scope/system.slice/docker-%s.scope" % (a, b), {a: "pc1"}), ("pc1", b, ""))
        self.assertEqual(place("0::/system.slice/docker-%s.scope/docker/%s" % (a, b), {a: "pc5"}), ("pc5", b, ""))
        self.assertEqual(place("0::/system.slice/docker-%s.scope" % b, {a: "pc1"}), ("pc3", b, ""))
        self.assertEqual(place("0::/system.slice/run-1.scope", {a: "pc1"}), ("pc3", None, "/system.slice/run-1.scope"))
        self.assertEqual([managed(x) for x in ("/system.slice/x.service", "/system.slice/system-getty.slice/getty@1.service", "/system.slice/run-1.scope", "", "/user.slice/user-0.slice/session-1.scope",
                                               "/user.slice/user-0.slice/user@0.service/init.scope", "/user.slice/user-0.slice/user@0.service/app.slice/x.service")], [True, True, False, False, False, True, False])

    def test_hosts(self):
        usual = "127.0.0.1\tlocalhost\n::1\tlocalhost ip6-localhost ip6-loopback\nff02::1\tip6-allnodes\n172.18.0.2\tabc\n"
        self.assertTrue(plain_hosts(usual, "abc", "abc", {"172.18.0.2"}))
        for more in ("172.18.0.9 storage.sv.internal\n", "172.18.0.2 storage.sv.internal\n", "127.0.0.1 storage.sv.internal\n"):
            self.assertFalse(plain_hosts(usual + more, "abc", "abc", {"172.18.0.2"}))

    def test_settings(self):
        c = dict(Id="a" * 64, Name="/pc1", Config=dict(Env=["PATH=/bin", "HELP=1"], Hostname="a" * 12, Cmd=["sleep"]), HostConfig=dict(Privileged=False, ExtraHosts=["x:1"], CgroupnsMode="private"),
                 NetworkSettings=dict(Networks=dict(bridge=dict(Aliases=["a" * 12, "pc1", "db"]))))
        self.assertEqual(sorted(settings(c, dict(Config=dict(Env=["PATH=/bin"])))), sorted(["env:HELP:" + sha("HELP=1")[:12], "host:x:1", "start:sleep", "network:bridge", "alias:bridge:db"]))


if __name__ == "__main__":
    unittest.main()
