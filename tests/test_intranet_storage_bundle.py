import json
import re
from pathlib import Path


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
