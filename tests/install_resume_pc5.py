"""Disposable hosted trial. The fifth member is cut off at one point and goes on through its real manager.

The cut is a SIGKILL of the packaged worker on the same volume. Everything after it is the field path:
pc5_manager's worker entry, the public inbox and `renew`, with the manager image and the fixed volume.
"""
import os
from pathlib import Path
import subprocess as sp
import sys

import pc5_manager
import pc5_renewal
from fixed_renewal_interruptions import command, inspect
from founding_linux import docker
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json, retain_control_certificate
from install_departure import check_fleet, journal, permit, read, say
from node_transition_approval import digest

CUT = {"recorded": ("write-before", "final-policy-replaced"), "placed": ("write-after", "stopped"),
       "stopped": ("stopped", "started"), "started": ("started", None)}


def run(linux, doc, csrs, secret, normal):
    from first_founding_real import authorize, split
    r, name = linux.r, os.environ["INV_STUCK"]
    install_cut, closing_cut = CUT[name.removeprefix("resume-pc5-")]
    cycle = RegularCycle(pilot=normal / "tools/lan_pilot.py", worker=normal / "deploy/lan/worker_leaf_rotation.py", state=linux.state,
                         worker_roots={n: linux.workers[s] for s, n in linux.ids.items()}, output=r.tmp / "output-1", bundle=r.tmp / "round-1")
    split(linux, cycle, csrs, 1, secret)
    last, batch = linux.ids["node5"], digest((cycle.bundle / "batch.json").read_bytes())
    assert str(cycle.workers[last]) == pc5_manager.BASE + "/worker"
    cfg = dict(linux.manager_cfg, nodes=dict(node5=last), generation=1)
    home, rounds = r.tmp / "pc5-home", pc5_manager.BASE + "/rounds/" + batch
    inbox = home / "renewal-node5" / batch
    running = lambda: inspect(linux.live["node5"][0])["State"]["Running"]
    phase = lambda: read(cycle.workers[last] / "leaf-rotation.json")["phase"]

    def put(step, files):
        folder = inbox / step
        for path in (home, home / "renewal-node5", inbox, folder):
            path.mkdir(mode=0o700, exist_ok=True)
        for old in folder.iterdir():
            old.unlink()
        for key, raw in files.items():
            (folder / key).write_bytes(raw)
            (folder / key).chmod(0o600)

    def renew(step, *more):
        pc5_renewal.run(cfg, home, [step, batch, *more])
        return read(inbox / "results" / (step.removeprefix("export-") + ("-" + more[1] if more else "") + ".json"))

    def resume(*more):
        done = sp.run([*pc5_manager.manager(cfg), pc5_manager.PREFIX + "worker", "resume-publication", "--worker-root", pc5_manager.BASE + "/worker",
                       "--bundle", rounds + "/inspect-install", *more], stdin=sp.DEVNULL, capture_output=True, timeout=180)
        assert done.returncode == 0 and running(), "the manager did not continue the publication"

    def base(node):
        return ["--worker-root", cycle.workers[node], "--bundle", cycle.bundle / "nodes" / node]

    def stage(node, value):
        path = cycle.output / "installed" / (node + ".json")
        publish_json(path, value)
        cycle.cp("stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", path)

    proposal = cycle.bundle / "nodes" / last
    put("inspect-install", {**{n: (proposal / n).read_bytes() for n in pc5_renewal.PROPOSAL | {"rotation.json"}},
                            "batch.json": (cycle.bundle / "batch.json").read_bytes()})
    renew("inspect-install", "--nonce", "b" * 64)
    check_fleet(cycle)
    for node in cycle.workers:
        if node != last:
            stage(node, checked_json(cycle.worker, "install", *base(node), "--fleet-check", permit(cycle, node)))
    command(cycle.worker, ["install", *base(last), "--fleet-check", permit(cycle, last)], case=install_cut, output=cycle.output)
    say("CUT install", name, install_cut, "phase", phase(), "running", running())
    if install_cut.startswith("write"):     # it still runs as before; within ten minutes a new permit is enough
        assert running()
        renew("inspect-install", "--nonce", "c" * 64)
        try:
            check_fleet(cycle)
            checked = True
        except RuntimeError:
            checked = False
        say("NEW whole-fleet check after", install_cut, "accepted" if checked else "refused")
        assert checked is (install_cut == "write-before"), "only a member with its old certificate is checked again"
    else:
        resume()
    put("install", {"fleet-check.json": permit(cycle, last).read_bytes()})
    stage(last, renew("install"))
    say("RESUMED install", name, "phase", phase())
    commits = cycle.output / "commits"
    retain_control_certificate(cycle.state, r.tmp / "retired-control")
    cycle.cp("commit-leaf-rotation-batch", "--bundle", cycle.bundle, "--output", commits)
    settled = []
    for node in cycle.workers:
        more = ["--commit-receipt", commits / (node + ".json"), *authorize(linux, doc, cycle, node, commits)]
        path = cycle.output / "settled" / (node + ".json")
        if node != last:
            checked_json(cycle.worker, "finalize", *base(node), *more)
            publish_json(path, checked_json(cycle.worker, "attest-finalized", *base(node)))
        else:
            at = lambda key: Path(more[more.index(key) + 1]).read_bytes()
            files = {"commit-receipt.json": at("--commit-receipt"), "first-release.json": at("--first-release"),
                     "first-release.sig": at("--first-release-signature")}
            put("finalize", files)
            if closing_cut:
                command(cycle.worker, ["finalize", *base(last), *more], case=closing_cut, output=cycle.output)
                say("CUT finalize", name, closing_cut, "phase", phase(), "running", running())
                was = running()
                try:
                    renew("finalize")
                    say("FINALIZED at once", name)
                except sp.CalledProcessError:
                    say("FINALIZE refused before resume", name, "running", was)
                    assert was is (closing_cut == "final-policy-replaced")
                    key = rounds + "/finalize/" + pc5_renewal.fingerprint(files)
                    flags = ("--commit-receipt", key + "/commit-receipt.json", "--first-operation", read(inbox / "finalize/first-release.json")["operation"],
                           "--first-batch-manifest", rounds + "/inspect-install/batch.json", "--first-release", key + "/first-release.json",
                           "--first-release-signature", key + "/first-release.sig")
                    if was:             # the final policy is on disk, the overlap policy is in the process
                        try:
                            resume(*flags)
                            raise RuntimeError("resumed while it still ran with the overlap policy")
                        except AssertionError:
                            say("RESUME while running refused", name)
                        import cut_stop_trial                   # what finalize itself would have done next
                        line = cut_stop_trial.allowed(linux, cycle, "node5")
                        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fieldtrial"))
                        import cut_stop
                        source = Path(cut_stop.__file__).read_bytes()
                        stop = lambda text: cut_stop.inside(cfg, home, batch, text, pc5_manager.manager, pc5_manager.BASE, pc5_renewal.fingerprint, source)
                        words = line.split()
                        for wrong in (" ".join([*words[:-1], str(int(words[-1]) - 121)]), line.replace("node5", "node4"), line.replace(batch, "0" * 64)):
                            try:
                                stop(wrong)
                            except ValueError:
                                assert running()
                            else:
                                raise RuntimeError("stopped with a wrong line")
                        stop(line)
                        assert not running()
                        say("CUT_STOPPED inside the manager", name)
                    resume(*flags)
                    renew("finalize")
                    say("FINALIZED after resume", name)
            else:
                value = renew("finalize")
                (inbox / "results/finalize.json").unlink()      # the answer was lost
                assert renew("export-finalize") == value
                say("FINALIZED, lost answer exported", name)
            publish_json(path, renew("attest-finalized"))
        settled.extend(["--finalized-receipt", path])
    cycle.cp("retire-leaf-rotation-batch", "--bundle", cycle.bundle, *settled)
    assert read(journal(cycle))["phase"] == "finalized" and running()
    say("DONE", name)
