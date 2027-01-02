"""Parts that need no machine: what counts as an official block, and what the allow list may say."""
import copy, json, unittest
from footprint import Block, Blocks, Refused, blocks_in, check_allow, compare, sha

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
        self.assertEqual([x for x, _ in self.b.read(T + "\n" + GOOD + second)], ["T0.1", "2.1", "3.1"])
        self.assertIsNone(self.b.read(T + "\n" + GOOD + "export A=1\n" + second))

    def test_one_other_character_is_not(self):
        for bad in (GOOD.replace("0700", "0755"), GOOD + "chmod 600 /etc/x\n", "export A=1\n" + GOOD, "mkdir /srv/new\n" + T + GOOD,
                    GOOD.replace("/srv/new", "$(id)"), GOOD.replace("/srv/new", "/srv/new; id"), GOOD.replace("/srv/new", "'a'\"'\"'b'"),
                    GOOD.replace("'a b'", "a b"), GOOD.replace("x<y>z", "x<q>z"), GOOD.replace("KEY='a b'\n", ""), GOOD.replace("ab12", "a`id`"),
                    GOOD[:-3], T, ""):
            self.assertIsNone(self.b.read(bad), bad)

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
    base = dict(format="sv-rehearsal-allow/1", noise=[], services=[], standins=[], allow=[])
    row = dict(id="a", machine="pc2", kind="file", what="/etc/ssh/ssh_host_*", change=["made"], category="virtual-pc", reason="the trial PC needs its own key")

    def refuse(self, field, **change):
        doc = copy.deepcopy(self.base)
        doc[field] = [dict(self.row, **change) if field == "allow" else change]
        with self.assertRaises(Refused, msg=str(change)):
            check_allow(doc)

    def test_entry(self):
        check_allow(dict(self.base, allow=[self.row]))

    def test_refused(self):
        for bad in (dict(what="/etc/*"), dict(what="/*"), dict(what="/root/*"), dict(what="/etc/saintvision/a"), dict(what="/etc/sa*"), dict(what="/etc/../root/x/y"),
                    dict(what="/opt/saintvision/repo/x"), dict(what="/root/sv-tools/x"), dict(what="/etc/ssh*/x"), dict(reason="ok"), dict(category="field-gap"), dict(machine="*"),
                    dict(change=[]), dict(change=["*"]), dict(kind="other"), dict(kind="env", what="*"), dict(extra=1)):
            self.refuse("allow", **bad)
        for bad in ("/etc", "/root", "/var/lib", "/run", "/", "/var/log*", "/var/lib/saintvision", "/run/sv-install-db"):
            self.refuse("noise", path=bad, reason="long enough reason")
        self.refuse("services", machine="pc3", kind="file", what="/etc/saintvision/x/y", running="container:api", reason="long enough reason")
        self.refuse("services", machine="pc3", kind="file", what="/var/*", running="container:api", reason="long enough reason")
        doc = dict(self.base, allow=[self.row, self.row])
        self.assertRaises(Refused, check_allow, doc)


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


if __name__ == "__main__":
    unittest.main()
