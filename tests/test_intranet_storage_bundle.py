import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "deploy" / "intranet" / "storage"
EVIDENCE = ROOT / "docs" / "vault" / "30_Development" / "Evidence" / "card151-intranet-storage-redacted.json"


def test_product_policy_has_only_product_and_u6_object_permissions():
    policy = json.loads((BUNDLE / "product-policy.json").read_text(encoding="utf-8"))
    assert policy == {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                "Resource": [
                    "arn:aws:s3:::saintvision-objects/saintvision/product/*",
                    "arn:aws:s3:::saintvision-objects/saintvision-u6/*",
                ],
            }
        ],
    }


def test_pitr_policy_separates_object_and_prefix_scoped_list_permissions():
    policy = json.loads((BUNDLE / "pitr-policy.json").read_text(encoding="utf-8"))
    statements = policy["Statement"]
    assert statements[0]["Action"] == [
        "s3:GetObject",
        "s3:PutObject",
    ]
    assert statements[0]["Resource"] == "arn:aws:s3:::saintvision-pitr/pilot/*"
    assert statements[1] == {
        "Effect": "Allow",
        "Action": "s3:ListBucket",
        "Resource": "arn:aws:s3:::saintvision-pitr",
        "Condition": {"StringLike": {"s3:prefix": ["pilot/*"]}},
    }


def test_minio_script_pins_image_and_keeps_container_boundary():
    script = (BUNDLE / "provision-minio.sh").read_text(encoding="utf-8")
    assert "coollabsio/minio@sha256:72b4794d" in script
    for required in (
        "--user \"$(id -u):$(id -g)\"",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "refusing to replace an unowned container",
        "preserved rollback container",
        'docker rename "$ROLLBACK_NAME" "$NAME"',
        "partial TLS input is forbidden",
        'set -- "$@" --certs-dir /certs',
        '[ "$TLS_ENABLED" = true ] && admin_host="$BIND_ADDRESS"',
        "timeout 3 docker exec -i",
        "until mc_ready",
        'printf \'%s\\n\' "$ADMIN_ALIAS" "$SVC_KEY" "$SVC_SECRET"',
        "IFS= read -r MC_HOST_local",
        'printf "%s\\n%s\\n" "$SVC_KEY" "$SVC_SECRET" | /usr/bin/mc admin user add local',
        'printf "%s\\n%s\\n" "$PITR_KEY" "$PITR_SECRET" | /usr/bin/mc admin user add local',
        "exec stdin, never host process arguments",
        '$ROOT_ENV:/run/secrets/root.env:ro',
        "/usr/bin/mc version enable local/saintvision-pitr",
    ):
        assert required in script
    assert "MINIO_CERTS_DIR" not in script
    assert '-e "MC_HOST_local=$ADMIN_ALIAS"' not in script
    assert '--env-file "$ROOT_ENV"' not in script
    assert not re.search(
        r"admin user add[^\n]*(?:\$SVC_SECRET|\$PITR_SECRET)", script
    ), "service secrets must be piped to mc, never placed after the command in argv"
    assert not re.search(
        r"docker (?:run|exec)[^\n]*(?:-e|--env)[^\n]*(?:ALIAS|SECRET|PASSWORD)",
        script,
    ), "credential variables must not enter docker argv through environment flags"
    for forbidden in ("docker system", "docker volume prune", "docker image prune", "sudo "):
        assert forbidden not in script
    assert '$CONFIG_DIR:/run/saintvision-intranet' not in script


def test_pitr_rehearsal_uses_uploaded_bytes_and_checks_replication_before_source_mutation():
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    for required in (
        "pg_receivewal --synchronous",
        "pg_basebackup",
        "pitr_archive_retention.py",
        "uploadDownloadDigestMatched",
        "recovery_target_time",
        "afterMarkerAbsent",
        "refusing to remove an unowned container",
        "SV_CODE_SHA must be a lowercase 40-hex commit",
        "pg_stat_replication",
        "source and restore PostgreSQL major versions differ",
        'SELECT NOT pg_is_in_recovery()',
        '"measuredRpoSeconds": None',
        '"targetGapSeconds"',
    ):
        assert required in script
    receiver_check = script.index("WAL receiver did not start")
    source_mutation = script.index('source_psql postgres -c "CREATE DATABASE $DB"')
    assert receiver_check < source_mutation
    for forbidden in ("docker system", "docker volume prune", "docker image prune", "rm -rf", "sudo "):
        assert forbidden not in script
    assert '$CONFIG_DIR:/run/saintvision-intranet' not in script
    assert 'trusted MinIO CA chain is absent' in script
    assert '-e "MC_HOST_pitr=' not in script
    assert '--env-file "$SOURCE_ENV"' not in script
    assert '$PITR_ENV:/run/secrets/pitr.env:ro' in script
    assert script.count('$SOURCE_ENV:/run/secrets/source.env:ro') == 3
    assert 'the host process arguments or Docker Config.Env' in script
    assert 'TLS operational acceptance is pending' not in script
    assert script.index('restore_started_ns="$(date +%s%N)"') < script.index(
        '"pitr/saintvision-pitr/pilot/rehearsals/$RUN_ID" /download'
    )


def test_redacted_operational_evidence_is_sha_and_time_bound():
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    assert len(evidence["codeSha"]) == 40
    assert evidence["observedAt"].endswith("Z")
    assert evidence["storageRoundtrip"]["status"] == "PASS"
    assert all(evidence["storageRoundtrip"]["checks"].values())
    assert evidence["scopeNegative"] == {
        "productCredentialToPitrBucketStatus": 403,
        "pitrCredentialToProductBucketStatus": 403,
    }
    assert evidence["pitrPreflight"]["status"] == "BLOCKED_EXTERNAL"
    assert evidence["pitrPreflight"]["sourceMutated"] is False
    assert evidence["pitrPreflight"]["measuredRpoSeconds"] is None


def test_pitr_transfer_containers_override_the_minio_image_entrypoint():
    """The pinned MinIO image's ENTRYPOINT is `minio`.

    Hosted run 46822358167 executed the unmodified runner: `docker run IMAGE /bin/sh ...`
    became `minio /bin/sh ...`, the upload exited 1 and nothing reached the bucket.
    """
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    body = script[script.index("mc_container() {"):script.index("MC_WRAPPER=")]
    assert body.count("--entrypoint /bin/sh") == 2
    assert script.count('"$MINIO_IMAGE" -ceu "$MC_WRAPPER" shell /usr/bin/mc') == 3
    assert '"$MINIO_IMAGE" /bin/sh' not in script


def test_pitr_restore_directory_is_reset_to_0700_after_the_object_store_roundtrip():
    """Hosted run 46822707601: the downloaded base backup came back 0755 and the
    restored PostgreSQL stopped with "data directory ... has invalid permissions"."""
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    copy = script.index('cp -a "$DOWNLOAD/backups/base-$RUN_ID" "$RESTORE"')
    chmod = script.index('chmod 700 "$RESTORE"')
    start = script.index('--name "$RESTORE_CONTAINER"')
    assert copy < chmod < start


def test_pitr_rebuilds_the_empty_directories_object_storage_drops():
    """Hosted run 46823124539: after the mode fix the restored PostgreSQL stopped with
    `could not open directory "pg_notify"` -- S3 keeps no empty directories."""
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    manifest = script.index('find backups wal -type d -print | LC_ALL=C sort) > "$RUN_DIR/source-dirs.txt"')
    upload = script.index("mc mirror --overwrite /evidence")
    rebuild = script.index('mkdir -p "$DOWNLOAD/$dir"')
    restore = script.index('cp -a "$DOWNLOAD/backups/base-$RUN_ID" "$RESTORE"')
    assert manifest < upload < rebuild < restore
    assert "downloaded directory manifest differs from the uploaded one" in script
    assert "downloaded directory tree differs from the source tree" in script
    assert "directory manifest entry is outside backups/ and wal/" in script
    assert '"directoryTreeRebuiltAndMatched": True' in script


def test_pitr_marker_timestamps_are_read_without_the_insert_command_tag():
    """Hosted run 46823642467: the target-time restore held only `before` and promoted,
    then the report crashed on '...094636\nINSERT 0 1' -- `psql -At` still prints the
    INSERT ... RETURNING command tag unless -q is given."""
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    inserts = [line for line in script.splitlines() if "RETURNING committed_at" in line]
    assert len(inserts) == 2
    for line in inserts:
        assert 'source_psql "$DB" -qAt -c' in line


CI = BUNDLE / "ci"


def test_pitr_report_source_kind_defaults_to_lan_pilot_and_is_enumerated():
    """Codex review finding 1: the hosted reports said `lan-pilot`. A real node keeps
    that default; the disposable harness declares `disposable-ci` explicitly."""
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    assert 'SOURCE_KIND="${SV_PITR_SOURCE_KIND:-lan-pilot}"' in script
    assert "SV_PITR_SOURCE_KIND must be lan-pilot or disposable-ci" in script
    assert '"source": {"kind": source_kind, "archiveModeObserved"' in script
    assert '"source": {"kind": source_kind},' in script  # BLOCKED_EXTERNAL report too
    assert '"kind": "lan-pilot"' not in script
    harness = (CI / "disposable-pitr-harness.sh").read_text(encoding="utf-8")
    assert "SV_PITR_SOURCE_KIND=disposable-ci sh \"$RUNNER\"" in harness
    assert "check report-source-kind-disposable" in harness


def test_pitr_runner_refuses_an_unknown_source_kind_before_any_side_effect(tmp_path):
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("POSIX sh is not available")
    env = dict(os.environ)
    env.update(
        SV_CODE_SHA="0" * 40,
        SV_PITR_SOURCE_KIND="bogus",
        SV_STORAGE_CONFIG_DIR=str(tmp_path / "cfg"),
        SV_PITR_WORK_ROOT=str(tmp_path / "work"),
        PATH=str(tmp_path / "nobin") + os.pathsep + env.get("PATH", ""),
    )
    result = subprocess.run(
        [sh, str(BUNDLE / "rehearse-pilot-pitr.sh")], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 2
    assert "SV_PITR_SOURCE_KIND must be lan-pilot or disposable-ci" in result.stderr
    assert not (tmp_path / "work").exists()


def _report_field_program() -> str:
    harness = (CI / "disposable-pitr-harness.sh").read_text(encoding="utf-8")
    start = harness.index("report_field() { python3 -c '") + len("report_field() { python3 -c '")
    end = harness.index("' \"$OUT/pitr-report.json\" \"$1\"; }", start)
    return harness[start:end]


def test_harness_report_field_distinguishes_absent_from_explicit_null(tmp_path):
    """Codex review finding 3: `<absent>` for a missing key or unreadable report, so an
    explicit-null assertion cannot pass on a missing metric."""
    program = _report_field_program()
    report = tmp_path / "report.json"

    def field(path: str) -> str:
        return subprocess.run(
            [sys.executable, "-c", program, str(report), path], capture_output=True, text=True, check=True
        ).stdout.strip()

    report.write_text(json.dumps({"measuredRpoSeconds": None, "status": "PASS", "restore": {"promoted": True}}))
    assert field("measuredRpoSeconds") == "null"
    assert field("measuredRtoSeconds") == "<absent>"
    assert field("status") == "PASS"
    assert field("restore.promoted") == "true"
    assert field("restore.missing") == "<absent>"
    assert field("status.deeper") == "<absent>"
    report.unlink()
    assert field("measuredRpoSeconds") == "<absent>"


def test_harness_asserts_zero_uploads_only_from_a_successful_inventory():
    """Codex review finding 2."""
    harness = (CI / "disposable-pitr-harness.sh").read_text(encoding="utf-8")
    assert "|| true\n" not in harness.split("# --- independent checks")[0].split("INVENTORY_TARGET=")[1]
    nothing = next(line for line in harness.splitlines() if "check nothing-uploaded" in line)
    assert '[ "$INVENTORY_RC" -eq 0 ]' in nothing and "bucket-versions.stderr" in nothing
    assert "check bucket-inventory-succeeded" in harness


def test_outer_teardown_covers_labelled_containers_new_volumes_and_scratch():
    """Codex review finding 4: removal errors are recorded, anonymous volumes are
    removed with the container, and a separate step inventories the daemon after."""
    harness = (CI / "disposable-pitr-harness.sh").read_text(encoding="utf-8")
    assert 'docker rm -f -v "$name"' in harness
    assert "rm-exit-%s" in harness
    assert 'echo "$?" > "$OUT/volumes-before.exit"' in harness
    outer = (CI / "verify-outer-teardown.sh").read_text(encoding="utf-8")
    for name in ("no-harness-containers", "no-runner-containers", "no-new-volumes", "scratch-removed",
                 "container-inventory-succeeded", "baseline-volume-inventory-succeeded",
                 "final-volume-inventory-succeeded", "harness-teardown-recorded-clean"):
        assert f"check {name} " in outer
    workflow = (ROOT / ".github/workflows/s01-st-pitr-hosted-rehearsal.yml").read_text(encoding="utf-8")
    assert workflow.index("verify-outer-teardown.sh") < workflow.index("assert_expectation.py")
    for control, expect in (
        ("inventory-failure", "bucket-inventory-succeeded,nothing-uploaded"),
        ("metric-key-absent", "rto-explicit-null"),
        ("teardown-leak", "outer:no-harness-containers,outer:no-new-volumes"),
        ("baseline-inventory-failure", "outer:baseline-volume-inventory-succeeded,outer:no-new-volumes"),
        ("final-inventory-failure", "outer:final-volume-inventory-succeeded,outer:no-new-volumes"),
    ):
        assert f"control: {control}\n            expect: '{expect}'" in workflow


def _write_evidence(out, control, failed_harness=(), failed_outer=(), drop=()):
    out.mkdir()
    if "verdict" not in drop:
        (out / "verdict.json").write_text(json.dumps({
            "control": control,
            "checks": {"a": "a" not in failed_harness, "b": "b" not in failed_harness},
        }))
    if "outer" not in drop:
        (out / "outer-teardown.json").write_text(json.dumps({
            "checks": {"x": "x" not in failed_outer, "y": "y" not in failed_outer},
        }))


@pytest.mark.parametrize(
    ("failed_harness", "failed_outer", "expect", "drop", "met"),
    [
        ((), (), "", (), True),
        (("a",), (), "a", (), True),
        ((), ("x",), "outer:x", (), True),
        (("a",), (), "", (), False),          # unexpected failure
        ((), (), "a", (), False),             # control that trips nothing
        (("b",), (), "a", (), False),         # control that trips the wrong check
        ((), (), "", ("verdict",), False),    # harness did not complete
        ((), (), "", ("outer",), False),      # outer teardown not verified
    ],
)
def test_expectation_requires_the_exact_failed_set(tmp_path, failed_harness, failed_outer, expect, drop, met):
    sys.path.insert(0, str(CI))
    try:
        import assert_expectation
    finally:
        sys.path.pop(0)
    out = tmp_path / "out"
    _write_evidence(out, "ctl", failed_harness, failed_outer, drop)
    assert (assert_expectation.main(["x", str(out), "ctl", expect]) == 0) is met
    assert json.loads((out / "expectation.json").read_text())["status"] == ("MET" if met else "NOT_MET")


def test_pitr_runner_removes_owned_containers_with_their_anonymous_volumes():
    """Hosted run 46830840190: every case left exactly one new anonymous volume after the
    harness removed its own containers with -v. The WAL receiver runs the postgres image
    (VOLUME /var/lib/postgresql/data) detached without a data mount, and remove_owned
    used `docker rm -f` without -v."""
    script = (BUNDLE / "rehearse-pilot-pitr.sh").read_text(encoding="utf-8")
    body = script[script.index("remove_owned() {"):script.index("mc_container() {")]
    assert 'docker rm -f -v "$name"' in body
    assert 'docker rm -f "$name"' not in script


def test_volume_inventory_status_is_never_taken_from_a_pipeline():
    """Codex review: `docker volume ls -q | sort` reports sort's status, so a failed
    inventory looked like a valid empty one in both phases."""
    for name in ("disposable-pitr-harness.sh", "verify-outer-teardown.sh"):
        text = (CI / name).read_text(encoding="utf-8")
        assert not re.search(r"docker volume ls[^\n]*\|", text), name


def _lines(values):
    return "".join(value + "\n" for value in values)


def _run_outer(tmp_path, *, baseline, baseline_exit, final, final_rc, control="none", ps=""):
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("POSIX sh is not available")
    out = tmp_path / "out"
    out.mkdir()
    fake = tmp_path / "bin"
    fake.mkdir()
    (out / "harness-resources.json").write_text(json.dumps({
        "harnessTag": "tag", "runnerRunId": "run", "scratch": (tmp_path / "gone").as_posix(),
        "control": control,
    }))
    if baseline is not None:
        (out / "volumes-before.txt").write_text(_lines(sorted(baseline)), newline="\n")
    if baseline_exit is not None:
        (out / "volumes-before.exit").write_text(f"{baseline_exit}\n", newline="\n")
    (out / "teardown.tsv").write_text("tag-source\trm-exit-0\nscratch\trm-exit-0\n", newline="\n")
    final_file = tmp_path / "final.txt"
    final_file.write_text(_lines(final), newline="\n")
    ps_file = tmp_path / "ps.txt"
    ps_file.write_text(ps, newline="\n")
    docker = fake / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        f'case "$1" in ps) cat "{ps_file.as_posix()}"; exit 0 ;; esac\n'
        'case "$*" in *sv-control-invalid*) echo "invalid filter" >&2; exit 1 ;; esac\n'
        f'cat "{final_file.as_posix()}"\n'
        f"exit {final_rc}\n",
        newline="\n",
    )
    shim = fake / "python3"
    shim.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n', newline="\n")
    for path in (docker, shim):
        path.chmod(0o755)
    env = dict(os.environ, OUT=str(out), PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""))
    subprocess.run([sh, str(CI / "verify-outer-teardown.sh")], env=env, check=True, capture_output=True, timeout=60)
    doc = json.loads((out / "outer-teardown.json").read_text())
    return doc["status"], {name for name, ok in doc["checks"].items() if not ok}


@pytest.mark.parametrize(
    ("kwargs", "status", "failed"),
    [
        # A valid empty inventory in both phases stays CLEAN.
        (dict(baseline=[], baseline_exit=0, final=[], final_rc=0), "CLEAN", set()),
        (dict(baseline=["v1"], baseline_exit=0, final=["v1"], final_rc=0), "CLEAN", set()),
        (dict(baseline=["v1"], baseline_exit=0, final=["v1", "v2"], final_rc=0), "NOT_CLEAN", {"no-new-volumes"}),
        # Failed baseline: recorded exit 1, or no recorded exit at all.
        (dict(baseline=[], baseline_exit=1, final=[], final_rc=0), "NOT_CLEAN",
         {"baseline-volume-inventory-succeeded", "no-new-volumes"}),
        (dict(baseline=[], baseline_exit=None, final=[], final_rc=0), "NOT_CLEAN",
         {"baseline-volume-inventory-succeeded", "no-new-volumes"}),
        # Failed final inventory with empty output: the case a `| sort` pipeline hid.
        (dict(baseline=[], baseline_exit=0, final=[], final_rc=1), "NOT_CLEAN",
         {"final-volume-inventory-succeeded", "no-new-volumes"}),
        (dict(baseline=[], baseline_exit=0, final=[], final_rc=0, control="final-inventory-failure"), "NOT_CLEAN",
         {"final-volume-inventory-succeeded", "no-new-volumes"}),
        (dict(baseline=[], baseline_exit=0, final=[], final_rc=0, ps="leftover\n"), "NOT_CLEAN",
         {"no-harness-containers", "no-runner-containers"}),
    ],
)
def test_outer_teardown_withholds_clean_on_any_failed_inventory(tmp_path, kwargs, status, failed):
    assert _run_outer(tmp_path, **kwargs) == (status, failed)

