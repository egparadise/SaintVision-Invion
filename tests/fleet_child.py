"""Bounded child status only. Never forward commands, stdout or exception text."""
import subprocess
import sys

STAGES = frozenset("""
inspect-source inspect-install fleet-check install finalize observe-floor attest-finalized verify-settled resume-publication
recover-final-publication inspect-recovery-settlement prepare-leaf-rotation-batch
stage-leaf-rotation-batch commit-leaf-rotation-batch retire-leaf-rotation-batch
revoke-node-certificate worker control handover csr replay readiness
backup encrypt decrypt recipient restore issuer docker cpu admission rotation
""".split())
REASONS = frozenset("""
exit signal timeout spawn invalid-output unexpected-success
floor-identity floor-ctime floor-length floor-pending floor-change floor-start
policy-expiry not-stopped not-started adoption host-layout permission missing invalid policy
""".split())


def public_child(line):
    parts = line.split(" ")
    return (len(parts) == 3 and parts[0] == "fleet-child"
            and parts[1] in STAGES and parts[2] in REASONS)


def report(stage, reason):
    if stage in STAGES and reason in REASONS:
        print("fleet-child", stage, reason, file=sys.stderr)


def run(stage, argv, *, expected=0, **kwargs):
    try:
        result = subprocess.run(argv, **kwargs)
    except subprocess.TimeoutExpired:
        report(stage, "timeout")
        raise
    except subprocess.CalledProcessError as exc:
        report(stage, "signal" if exc.returncode < 0 else "exit")
        raise
    except OSError:
        report(stage, "spawn")
        raise
    if result.returncode != expected:
        report(stage, "signal" if result.returncode < 0 else "exit" if result.returncode else "unexpected-success")
    return result


def output(stage, argv, **kwargs):
    return run(stage, argv, check=True, stdout=subprocess.PIPE, **kwargs).stdout
