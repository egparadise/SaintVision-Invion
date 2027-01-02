"""S15 continuation. Real short observer + diagnostic, never a release verdict."""
import hashlib
import importlib.util
import json
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

PRODUCT = "825de23c349467ee959921bf426ded0194bdb7a8"
TOOLS = {
    "external_monotonic_observer": "f7182646650c45cfe65cc2ff8a3b92bdaa7157e2ebf7fa28c790f6f871e0d3a8",
    "founding_observation_report": "6d7cbb5cbceef9f802ac55f5a3efab3da9b44176e9f3b8dccf6268fcae1ed125",
}
PINS = {'155': (('25-server-restart.md', 'bash', 'a9dd52b2f15c22754bac2c74a9d5c4fb3da33ca7a3774c6efdd6c63ac897ac78'),),
 '186': (('11-final-acceptance.md', 'bash', '4bc613f76bf1bc291e66d59577e229f1b40d95d2572dc2019d01c76482f0bf45'),),
 '189': (('33-observation-start.md', 'powershell', 'dcdd7007049a2a3ea4a042dd73102a5b62be8806b6d47320a9cc6db5c1c6a379'),),
 '197': (('35-site-preparation.md', 'bash', '7ad5b0eef3980c8f2cedad76a9b8f2e2520d9c41087ad8202d69dd6320494e89'),),
 '198b': (('37-login-keys.md', 'bash', '820f64764761d80103edbefbe666904ae02857f6bfbc48bcd8f0963a10f7901d'),),
 '199b': (('38-pc5-screen.md', 'bash', 'ec54107dd8d4b9b500cf03cce5a9e2cddf830e4eaf4177a7511cc4466c3500a0'),),
 '199d': (('38-pc5-screen.md', 'bash', 'f9ddbd0b591c1152dd20b50e4e2fe726781f8fe51a6a408de70af849970a55cd'),
          ('38-pc5-screen.md', 'powershell', '9dad8ace6c81c8f8fbf1b1cdc89e1de7ad5579cf5a085e63286af60865b27f19')),
 '199e': (('38-pc5-screen.md', 'bash', 'a6bf905c9a83d67b6c5ff3ac820603389a146c0bcf47aefb14f01f7253f65025'),
          ('38-pc5-screen.md', 'powershell', 'b4ddcdce1906a2f89513f6e6d751bae743e37500748f23e199f12b99009d66a9')),
 '201': (('33-observation-start.md', 'powershell', '26687a66e7adc2b40bacd439574b2c5a193b53ce830221e2518d52ba5f9ea654'),),
 '202': (('33-observation-start.md', 'bash', 'f41204909078d379c6c6a907f16531efa2aba3ef8cb11ea093b072eb66bf7d99'),),
 '214': (('13-pitr.md', 'bash', '7bccbd625ee680f9eaad31dab7d66de16e43b5c348e78d12b32b074cf0d35ef5'),),
 '235b': (('52-boot-approval.md', 'bash', '2af1d993bddd3a744607d0c622f4c4f3b83850158b5f812308918272e2a8d6ce'),),
 '252b': (('56-field-tools.md', 'bash', 'd9788d8bd9b91427747b8dde617da6143feb9435e865f83ade41a94972da39db'),),
 '268': (('13-pitr.md', 'bash', 'caf920d4fcce7cfc5062a5c68dd70abc0de505f0eef7093ea1587cdc5b600c72'),),
 '300': (('66-server-switch.md', 'bash', '8a3eeacee76be416cf36c89c1f21ce2c8bb0dfad3da4fe74dd75cb4569398eb7'),),
 '301': (('66-server-switch.md', 'bash', '3dbe67ae4bbd9f1557066246e61ef3f8de7ef7cfc83fb59068bf21b767b7250b'),),
 '302': (('66-server-switch.md', 'bash', '526502fd801c75721515cd95c48b5e092339d3a97f1091276a06c1a2221fc6e6'),),
 '303': (('66-server-switch.md', 'bash', 'ddb68cbe446957697ef4c179db96a634af61bd9cd4efdf5f006a2e1d4b7dcba9'),),
 '304': (('66-server-switch.md', 'bash', '27c0724826529858961e6e239e795f8cd6600041b1641c8cb8559022c949864e'),),
 '305': (('69-observation-inputs.md', 'bash', '96e14d14d7b7378c8e86c864dbefabe9c78e333b08d77d89f666fedd32fe3f03'),),
 '306': (('69-observation-inputs.md', 'powershell', '5466063a98531d224d8f049087052033998aa4c42c4febdeef0cf3edea51622e'),
         ('69-observation-inputs.md', 'bash', '095eaa86ea968208c4f8df325d341398936a1d4b71fce113f1be0d03678ce733')),
 '307': (('69-observation-inputs.md', 'bash', 'ef96f109ed0bcd14f5d4d3900561f2651daaca9dae1562977ee45dfc79905e63'),),
 '308': (('69-observation-inputs.md', 'powershell', 'ec96386f0bc14e808693eac59cf7f1444faa14afe2b657ee467bf57ee6986d48'),),
 '309': (('69-observation-inputs.md', 'powershell', '8a754550e5cfac5bd495580ddc2b93adc8938a6125a269441cb1eaf3a3174ebd'),),
 '335': (('68-observation-link.md', 'bash', '78a7f3fa1e254920afab71da7ad4fb9c649ab9f7fdb639da54da7e5012d8ab58'),),
 '336': (('68-observation-link.md', 'powershell', 'b9b0303e1864148d64a73c94af6c30806e02075cb4a79492884575e5808299b6'),),
 '337': (('68-observation-link.md', 'powershell', 'ea41803f98ed9faaaf26e123cc0d591f314447f080ff2416d64c78d0807cf78b'),),
 '70': (('11-final-acceptance.md', 'bash', '917e1595a062aac06ea25f874322d4ad85d609aefe6f3e37252d0173e36efcce'),)}


def need(ok, reason):
    if not ok:
        raise RuntimeError("S16 trial: " + reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def collect(sources):
    parts = {}
    for n, pins in PINS.items():
        entries = sources.get(n, ())
        need(len(entries) == len(pins), "count " + n)
        for i, ((file, shell, body), expected) in enumerate(zip(entries, pins), 1):
            need((file, shell, digest(body.encode())) == expected, "source " + n)
            parts[n, i] = body
    return parts


@contextmanager
def product_modules(repo):
    # Use a private package so report() resolves precisely the verified observer.
    name = "_short_" + uuid4().hex
    keys = [name]
    pkg = type(sys)(name)
    pkg.__path__ = []
    sys.modules[name] = pkg
    try:
        for tool, pin in TOOLS.items():
            path = Path(repo) / "tools" / (tool + ".py")
            raw = path.read_bytes()
            need(digest(raw) == pin, "product " + tool)
            key = name + "." + tool
            spec = importlib.util.spec_from_file_location(key, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[key] = module
            keys.append(key)
            setattr(pkg, tool, module)
            exec(compile(raw, str(path), "exec"), module.__dict__)
        yield pkg.external_monotonic_observer, pkg.founding_observation_report
    finally:
        for key in reversed(keys):
            sys.modules.pop(key, None)


def boundary(folder, mapping, batch, phase, at):
    files = []
    for alias, node in mapping.items():
        def tag(field):
            return digest((batch + alias + field).encode())
        row = dict(node=node, tenant="00000000-0000-4000-8000-000000000001",
                   epoch="00000000-0000-4000-8000-000000000002",
                   boot="00000000-0000-4000-8000-" + tag("boot")[:12],
                   container=tag("container"), policy=tag("policy"), certificate=tag("cert"),
                   started="2020-01-01T00:00:00Z", at=at.isoformat())
        path = folder / (phase + alias)
        path.write_text(json.dumps(row), encoding="utf-8")
        files.append(path)
    return files


def short(obs, report, folder, batch):
    mapping = {"PC" + str(i): "nod_" + str(i).zfill(26) for i in range(1, 6)}
    targets = tuple(obs.Target(a, "127.0.0.1", 12000+i, a != "PC5", a == "PC5")
                    for i, a in enumerate(mapping))
    plan = obs.Plan("inventory-five-node-r1", "OBS1", targets, cadence_seconds=1,
                    max_gap_seconds=3, connect_timeout=0.5, duration_seconds=3,
                    self_observed_target="PC5", progress_interval_seconds=2)

    def interrupt(delay):
        import time
        if abandoned.read_bytes().count(b"\n") >= 2:
            raise KeyboardInterrupt
        time.sleep(delay)

    def probe(host, port, timeout):
        return True, None

    abandoned = folder / "abandoned"
    try:
        obs.Observer(plan, clock=obs.Clock(sleep=interrupt), probe=probe).run(abandoned)
    except KeyboardInterrupt:
        pass
    else:
        raise RuntimeError("interrupt missing")
    broken = obs.summarize(abandoned)
    need(obs.exit_code(broken) == 3 and broken["sampleCount"] == 1 and
         "receipt" not in broken, "interruption")
    progress = folder / "progress"
    progress.touch()
    stalled = obs.verify_progress(abandoned, progress, now=datetime.now(timezone.utc)+timedelta(seconds=10))
    need(stalled["status"] == "STALLED" and not stalled["verified"], "stalled")
    print("S16_SHORT_STOP_REJECTED", flush=True)
    before = boundary(folder, mapping, batch, "before", datetime.now(timezone.utc))
    samples = folder / "fresh"
    with progress.open("a", encoding="utf-8", newline="\n") as log:
        def record(row):
            print(json.dumps(row), file=log, flush=True)
        obs.Observer(plan, probe=probe).run(samples, progress=record)
    after = boundary(folder, mapping, batch, "after", datetime.now(timezone.utc))
    summary = obs.summarize(samples)
    need(summary["complete"] and summary["sampleCount"] == 3 and
         summary["coveragePpm"] == 1000000 and not summary["publishable"] and
         "receipt" not in summary and obs.exit_code(summary) == 4, "short result")
    verified = obs.verify_progress(samples, progress)
    need(verified["verified"], "short progress")
    mixed = folder / "mixed"
    mixed.write_bytes(abandoned.read_bytes() + samples.read_bytes())
    try:
        obs.summarize(mixed)
    except obs.ObserverInputError:
        pass
    else:
        raise RuntimeError("joined windows accepted")
    reader = folder / "mapping"
    reader.write_text(json.dumps({"nodes": mapping}), encoding="utf-8")
    args = SimpleNamespace(samples=samples, progress=progress, reader=reader, before=before, after=after)
    result = report.report(args)
    need(result["diagnosticOnly"] and not result["independent"] and result["observerExit"] != 0
         and set(result["devices"]) == set(mapping), "diagnostic")
    flags = ("hostReboot","containerChanged","startedAgain","certificateChanged","peerPolicyChanged")
    need(not any(device[key] for device in result["devices"].values() for key in flags), "boundary")
    changed = json.loads(after[-1].read_bytes())
    changed["certificate"] = digest(b"synthetic replacement")
    after[-1].write_text(json.dumps(changed), encoding="utf-8")
    need(report.report(args)["devices"]["PC5"]["certificateChanged"], "changed certificate")
    print("S16_FRESH_SHORT_DIAGNOSTIC_ONLY", flush=True)
    return dict(seconds=3, samples=3, stalled=True, joinedRejected=True, eligible=False,
                observerExit=result["observerExit"], boundary="synthetic", receipt=None)


def inputs(c):
    need(sys.version_info >= (3, 11), "Python 3.11+ for UTC Z")
    need(c.get("product") == PRODUCT and c.get("s15_synthetic") is True and
         all(c.get(k) is True for k in ("s15_started", "s15_verified", "s15_assigned"))
         and c.get("origin") == "https://127.0.0.1:18443", "S15 incomplete")
    need(not any(k in c for k in ("s16_started", "s16_trial", "s17_trial")), "duplicate")
    need(c["s0_project"] and c["s0_project"] != c["s15_project"] and
         re.fullmatch("prj_[0-9A-HJKMNP-TV-Z]{26}", c["s15_project"]) and
         re.fullmatch("wsp_[0-9A-HJKMNP-TV-Z]{26}", c["s15_workspace"]), "target")
    legacy = tuple(sorted(c["workspace_ids"]))
    need(len(legacy) == len(set(legacy)) == 3 and legacy == c["workspace_gate"].ids
         and all(legacy) and c["s15_workspace"] not in legacy, "legacy workspaces")
    times = c["second_times"]
    need(times["back"] <= times["unassigned"] <= times["finished"], "retirement")
    first, second = c["first_cycle"], c["second_cycle"]
    for cycle in first, second:
        need(cycle["custody_closed"] is True and cycle["hold_at_retire"] is False and
             cycle["operation"] and re.fullmatch("[0-9a-f]{64}", cycle["batch"]), "custody")
    need(first["normal"] == second["normal"] and
         all(first[k] != second[k] for k in ("operation", "batch", "bundle")), "reuse")
    for path, pin in ((Path(second["bundle"]) / "batch.json", second["batch"]),
                      (Path(c["config_dir"]) / "api.json", c["api_pin"])):
        need(not path.is_symlink() and path.is_file() and digest(path.read_bytes()) == pin, "input drift")
    parts = collect(c["s16_sources"])
    for n in "199d", "199e":
        need(c["middle_blocks"][n, "bash"] == parts[n, 1], "screen drift")
    return parts


def observation(parts, adapter, check_keys, measure):
    """Exercise the handoffs in order. No shell evaluation or Windows access here."""
    import time
    from contextlib import ExitStack

    def step(n, action, i=1):
        return adapter(n, action, i, parts[n, i])

    step("336", "prepare")
    step("306", "pc5")
    step("306", "pc3", 2)
    step("308", "fill")
    step("308", "compare")
    step("201", "prepare")
    for i in range(1,5):
        step("235b", "look-pc" + str(i))
    step("268", "start")
    start = time.monotonic()
    step("199e", "screen-off", 2)
    step("199e", "pc3-off")
    with ExitStack() as stack:
        stack.callback(step, "335", "close")
        step("335", "open")
        stack.callback(step, "337", "Remove")
        stack.callback(step, "337", "Stop")
        step("337", "Start")
        step("309", "before")
        remaining = step("335", "check")
        need(type(remaining) is int and 1510 <= remaining <= 1560, "watch minutes")
        need(step("189", "check") == "SAME", "registration")
        check_keys(parts, "202")
        need(time.monotonic()-start <= 3000, "start deadline")
        step("189", "start")
        result = measure()
        need(result["eligible"] is False and result["seconds"] < 86400, "field evidence")
        need(step("189", "after") == "SHORT", "false qualification")
        step("309", "after")
        step("309", "report")
    return result


class SyntheticLink:
    """Record substituted actions separately from any invoked field block."""
    def __init__(self):
        self.calls = []

    def __call__(self, n, action, i, raw):
        need(digest(raw.encode()) == PINS[n][i-1][2], "link source")
        self.calls.append(f"{n}.{i}/{action}")
        return {("335","check"):1559, ("189","check"):"SAME", ("189","after"):"SHORT"}.get((n,action))


def exercise(c, prepare, screen, visit):
    parts = inputs(c)
    c["s16_started"] = True
    batch = c["second_cycle"]["batch"]
    with product_modules(c["repo"]) as (obs, report), tempfile.TemporaryDirectory() as tmp:
        link = SyntheticLink()
        c["s16_substitutions"] = link.calls
        c["s16_trial"] = observation(parts, link, prepare, lambda: short(obs, report, Path(tmp), batch))
    # Separate synthetic UI exercise, never the continuation of a qualified 24h window.
    with screen():
        prepare(parts, "186")
        visit()
    c["s17_trial"] = dict(owner=None, reviewer=None, operationalApproval=False,
                          formalAcceptance=False, reason="정식 수락 미충족: 다른 사람 없음")
    print("S17_TRIAL_SCREEN_CLOSED_NO_ACCEPTANCE", flush=True)
    return c


def workspaces(page, ctx, expect):
    selector = page.get_by_test_id("project-selector")
    for project, ids in ((ctx["s15_project"], (ctx["s15_workspace"],)),
                         (ctx["s0_project"], ctx["workspace_gate"].ids)):
        if selector.input_value() != project:
            selector.select_option(project)
        expect(selector).to_have_value(project)
        for workspace in ids:
            page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
            card = page.get_by_test_id("workspace-card-" + workspace)
            expect(card).to_be_visible(timeout=20000)
            if project == ctx["s0_project"]:
                card.get_by_role("button", name="Studio에서 열기").click()
                expect(page.get_by_test_id("studio-workspace-chip")).to_contain_text(workspace)


def run(ctx):
    from s15_after import Work, hosted, verify_target
    from second_finish import custody_pair
    from playwright.sync_api import expect
    hosted(ctx)
    inputs(ctx)
    custody_pair(ctx["first_cycle"], ctx["second_cycle"])
    verify_target(ctx)
    work = Work(ctx)

    def prepare(parts, n):
        work.b = {**work.b, (n, 1): parts[n, 1]}
        if n == "202":
            marker = "LOGIN_KEYS_CHECKED"
            text = work.nb(n)
        else:
            raw = (Path(ctx["config_dir"]) / "api.json").read_bytes()
            need(digest(raw) == ctx["api_pin"], "API changed")
            enabled = json.loads(raw).get("userUploads", False)
            need(type(enabled) is bool, "upload decision missing")
            marker = "LOGIN_KEYS_OK" if enabled else "UPLOADS_OFF_AS_DECIDED"
            text = work.nb(n, CHECK="keys" if enabled else "off")
        need(len([line for line in text.splitlines() if re.fullmatch(
            marker + r" \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", line)]) == 1, "NB-" + n)

    def visit():
        page = ctx["browser"].new_page()
        try:
            ctx["login"](page)
            try:
                workspaces(page, ctx, expect)
            finally:
                page.get_by_role("button", name="로그아웃", exact=True).click()
                expect(page.get_by_role("button", name="조직 계정으로 로그인")).to_be_visible(timeout=20000)
        finally:
            page.close()

    return exercise(ctx, prepare, ctx["approval_screen"], visit)
