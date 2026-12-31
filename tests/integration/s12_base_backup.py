"""The operator's base backup, its off-site copy and the ways each of them must be refused.

Used by s12_acceptance_case.py on its disposable server. The commands are the ones an operator runs;
faults are caused from outside, by programs placed in front of ``docker`` and ``age``.
"""

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from pitr_archive_retention import load_backups

NAME, SOURCE, COPY = "base-1.tar.age", "ci-source/", "ci-copy/"


class BaseBackup:
    def __init__(self, a, work: Path, container: str, query, wait):
        self.a, self.container, self.query, self.wait = a, container, query, wait
        self.root = work / "base"
        self.work, self.source, self.shims = (self.root / name for name in ("work", "source", "shims"))
        for folder in (self.root, self.work, self.source, self.shims):
            folder.mkdir(mode=0o700)
        # Another device than the source: the off-site command compares them.
        self.away = work / "away"
        assert self.away.stat().st_dev != self.source.stat().st_dev
        self.key = self.root / "identity"
        subprocess.run(["age-keygen", "-o", str(self.key)], check=True, capture_output=True)
        self.recipient = subprocess.run(["age-keygen", "-y", str(self.key)], check=True, capture_output=True, text=True).stdout.strip()
        self.map = self.root / "domains.json"
        self.map.write_text(json.dumps({"schemaVersion": "inv-off-site-failure-domains:2", "domains": [
            {"id": "ci-source", "mounts": [{"locationPrefix": SOURCE, "readRoot": str(self.source)}]},
            {"id": "ci-copy", "mounts": [{"locationPrefix": COPY, "readRoot": str(self.away)}]}]}))

    # -------------------------------------------------------------- the commands

    def arguments(self, name=NAME, **changes):
        values = {"tenant": self.a.e.tenant, "actor": self.a.users["requester"], "container": self.container, "recipient": self.recipient,
                  "work": self.work, "out": self.source / name, "location-ref": SOURCE + name} | changes
        return [sys.executable, "tools/record_base_backup.py", *(part for key, value in values.items() for part in ("--" + key, str(value)))]

    def environment(self, docker=None):
        env = dict(os.environ, INV_BASE_BACKUP_DSN=self.a.e.owner)
        if docker:
            env["PATH"] = f"{self.shim('docker', docker).parent}:{env['PATH']}"
        return env

    def take(self, name=NAME, docker=None, **changes):
        done = subprocess.run(self.arguments(name, **changes), env=self.environment(docker), capture_output=True, text=True, timeout=300)
        assert self.a.e.owner not in done.stdout + done.stderr and "Traceback" not in done.stderr, done.stderr
        body = json.loads(done.stdout)
        print("base backup:", name, done.returncode, body.get("status"), body.get("reason", ""), flush=True)
        return done.returncode, body

    def off_site(self, source, name=NAME):
        done = subprocess.run([sys.executable, "tools/record_off_site_backup.py", "--tenant", str(self.a.e.tenant), "--failure-domains", str(self.map),
                               "--actor", self.a.users["requester"], "--json", "record", "--source-backup-id", source, "--location-ref", COPY + name],
                              env=dict(os.environ, INV_OFFSITE_RECORD_DSN=self.a.e.owner), capture_output=True, text=True, timeout=300)
        body = json.loads(done.stdout)
        print("off-site copy:", done.returncode, body.get("status"), body.get("reason", ""), flush=True)
        return done.returncode, body

    def shim(self, program, action):
        """The real program, with one thing done to the backup around it."""
        folder = self.shims / hashlib.sha256((program + action).encode()).hexdigest()[:12]
        folder.mkdir(exist_ok=True)
        path = folder / program
        path.write_text(f"#!/bin/bash\nreal={shutil.which(program)}\nplain=({self.work}/plain-*)\n{action}\n")
        path.chmod(0o755)
        return path

    def rows(self):
        return self.query("SELECT backup_id,kind,off_site,verified,checksum_sha256,byte_size,location_ref,verified_at,completed_at,retention_until"
                          " FROM public.backup_records WHERE tenant_id=%s ORDER BY backup_id", (self.a.e.tenant,))

    def nothing_left(self, name):
        assert not list(self.work.glob("plain-*")) and not (self.source / name).exists() and not (self.source / f".{name}.partial").exists()
        assert not self.label(name).parent.exists()

    def label(self, name):
        return self.source / name.removesuffix(".tar.age") / "backup_label"

    # -------------------------------------------------------------- one good backup

    def record_and_copy(self):
        before = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        code, taken = self.take()
        assert code == 0 and taken["status"] == "recorded", taken
        self.nothing_left("other")
        sealed = (self.source / NAME).read_bytes()
        assert (taken["sha256"], taken["bytes"]) == (hashlib.sha256(sealed).hexdigest(), len(sealed)) and sealed.startswith(b"age-encryption.org/v1\n")
        row, = self.rows()
        assert row[:7] == (taken["backupId"], "base", False, True, taken["sha256"], taken["bytes"], SOURCE + NAME)
        assert before <= row[8] <= row[7] and row[8] == dt.datetime.fromisoformat(taken["completedAt"])
        event, = self.query("SELECT detail FROM public.audit_events WHERE tenant_id=%s AND action='backup.base_recorded'", (self.a.e.tenant,))
        for name in ("plaintextSha256", "plaintextBytes", "sha256", "bytes", "manifestSha256", "systemIdentifier", "startLsn", "stopLsn", "backupLabel"):
            assert event[0][name] == taken[name], name
        kept, = load_backups(self.source)  # what decides which WAL is kept
        assert (kept.name, kept.taken_at) == ("base-1", dt.datetime.fromisoformat(taken["startedAt"])) and self.label(NAME).read_text() == taken["backupLabel"]
        shutil.copyfile(self.source / NAME, self.away / NAME)
        code, away = self.off_site(taken["backupId"])
        assert code == 0 and away["status"] == "recorded" and away["observedSha256"] == taken["sha256"], away
        self.taken, self.copy = taken, away["backupId"]
        return taken, away["backupId"]

    def open_the_copy(self, target: Path):
        """What the restore host does: only it holds the key."""
        tar = self.root / "opened.tar"
        subprocess.run(["age", "-d", "-i", str(self.key), "-o", str(tar), str(self.away / NAME)], check=True, capture_output=True)
        with tar.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == self.taken["plaintextSha256"]
        assert tar.stat().st_size == self.taken["plaintextBytes"]
        from verify_backup_artifact import verify_physical_backup_archive
        assert verify_physical_backup_archive(tar).sha256 == self.taken["plaintextSha256"]
        target.mkdir(mode=0o700, parents=True)
        subprocess.run(["tar", "-xpf", str(tar), "-C", str(target)], check=True)
        tar.unlink()
        subprocess.run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{target}:/backup:ro",
                        os.environ["INV_S12_POSTGRES_IMAGE"], "pg_verifybackup", "/backup"], check=True, capture_output=True)
        return target

    # -------------------------------------------------------------- what must not be recorded

    def refusals(self, other: str):
        kept = self.rows()
        after = lambda program, action: f'"$real" "$@"; code=$?\n[[ " $* " != *" {program} "* ]] || {{ plain=({self.work}/plain-*); {action}; }}\nexit $code'
        flip = "printf '\\xff\\x00\\xff' | dd of=\"$plain/{}\" bs=1 seek=20 conv=notrunc status=none"
        wal = 'f=$(ls "$plain"/pg_wal/0* | head -1); printf "\\0%.0s" {1..512} | dd of="$f" bs=1 conv=notrunc status=none'
        cases = {
            "damaged file": dict(docker=after("pg_basebackup", flip.format("global/pg_control"))),
            "missing file": dict(docker=after("pg_basebackup", 'rm "$plain/base/1/PG_VERSION"')),
            "damaged WAL": dict(docker=after("pg_basebackup", wal)),
            "changed after the check": dict(docker=after("pg_verifybackup", flip.format("base/1/1259"))),
            "WAL changed after the check": dict(docker=after("pg_verifybackup", wal)),
            "added after the check": dict(docker=after("pg_verifybackup", 'echo x > "$plain/base/1/extra"')),
            "backup of another cluster": dict(docker=f'args=("$@"); [[ " $* " != *" pg_basebackup "* ]] || for i in "${{!args[@]}}"; do '
                                                     f'[[ ${{args[i]}} != container:* ]] || args[i]=container:{other}; done\nexec "$real" "${{args[@]}}"'),
            "container of another cluster": dict(container=other),
            "WAL archiving off": dict(docker='[[ "$*" != *archive_mode* ]] || { echo off; exit; }\nexec "$real" "$@"'),
            "age fails late": dict(age=self.shim("age", '"$real" "$@"; exit 1')),
            "age stops early": dict(age=self.shim("age", "head -c 1000; exit 1")),
            "an identity for a recipient": dict(recipient="AGE-SECRET-KEY-1" + "Q" * 58),
            "unknown tenant": dict(tenant="00000000-0000-4000-8000-000000000000"),
            "unknown actor": dict(actor="nobody"),
            "location of another name": {"location-ref": SOURCE + "else.tar.age"},
        }
        expected = {"damaged file": "pg_verifybackup failed", "missing file": "pg_verifybackup failed", "damaged WAL": "pg_verifybackup failed",
                    "changed after the check": "the backup changed after PostgreSQL verified it", "WAL changed after the check": "the backup changed after PostgreSQL verified it",
                    "added after the check": "the backup changed after PostgreSQL verified it", "backup of another cluster": "the backup is of another cluster",
                    "container of another cluster": "the DSN is not the server of that container", "age fails late": "age failed", "age stops early": "age failed",
                    "WAL archiving off": "archive_mode is off: turn on WAL archiving before taking a base backup",
                    "unknown tenant": "--actor is not an active user of --tenant", "unknown actor": "--actor is not an active user of --tenant"}
        for number, (what, change) in enumerate(cases.items()):
            name = f"bad-{number}.tar.age"
            code, body = self.take(name, **change)
            assert code == 1 and body["reason"] == expected.get(what, body["reason"]), (what, body)
            self.nothing_left(name)
            assert self.rows() == kept, what

        # Repeated: the same record, unchanged. A changed file is not adopted, and neither is one without a record.
        code, body = self.take()
        assert code == 0 and body == self.taken | {"status": "replayed"} and self.rows() == kept
        text = self.label(NAME).read_text()
        self.label(NAME).unlink()  # lost after the commit: repeating the command brings it back
        assert self.take()[1]["status"] == "replayed" and self.label(NAME).read_text() == text and self.rows() == kept
        for file, again in ((self.source / NAME, self.take), (self.away / NAME, lambda: self.off_site(self.taken["backupId"]))):
            good = file.read_bytes()
            file.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
            code, body = again()
            assert code == 1 and body["status"] == "refused" and self.rows() == kept, body
            file.write_bytes(good)
        loose = self.source / "loose.tar.age"
        shutil.copyfile(self.source / NAME, loose)
        code, body = self.take(loose.name)
        assert code == 1 and "without a record" in body["reason"] and loose.exists() and self.rows() == kept
        loose.unlink()

        # Plaintext that cannot be removed: neither a new record nor a repeated command may look finished.
        stuck = self.work / "plain-stuck/base"
        stuck.mkdir(parents=True)
        (stuck / "1").touch()
        stuck.chmod(0o500)
        for name in ("stuck.tar.age", NAME):
            code, body = self.take(name)
            assert code == 1 and body["reason"].startswith("plaintext could not be removed") and self.rows() == kept
        assert (stuck / "1").exists() and not (self.source / "stuck.tar.age").exists()
        stuck.chmod(0o700)
        assert self.take()[1]["status"] == "replayed" and not list(self.work.glob("plain-*"))
        self.interruptions()

    # -------------------------------------------------------------- stopped at the worst moments

    def start(self, name, docker=None, **changes):
        # Its own session, as from a terminal; the signals are sent to the command alone.
        return subprocess.Popen(self.arguments(name, **changes), env=self.environment(docker), stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)

    def stopped(self, what, name, process):
        """Ended by a signal: nothing is left, nothing is recorded, and the same command then works."""
        kept = self.rows()
        out, err = process.communicate(timeout=60)
        print("stopped:", what, process.returncode, out.decode().strip(), flush=True)
        assert process.returncode == 2 and json.loads(out)["reason"] == "stopped by a signal" and b"Traceback" not in err, err
        self.nothing_left(name)
        assert not self.helpers() and self.rows() == kept
        self.again(name)

    def again(self, name):
        kept = self.rows()
        code, body = self.take(name)
        assert code == 0 and body["status"] == "recorded" and not list(self.work.glob("plain-*")) and not self.helpers()
        assert len(self.rows()) == len(kept) + 1

    def helpers(self):
        return subprocess.run(["docker", "ps", "-aq", "--filter", "name=sv-base-backup-"], check=True, capture_output=True, text=True).stdout.split()

    def interruptions(self):
        def stuck_age(mark):
            return self.shim("age", f"echo $$ > {mark}.new; mv {mark}.new {mark}; exec sleep 120")

        # One signal, and two in a row, while age does not read.
        for what, signals in (("once", [signal.SIGTERM]), ("twice", [signal.SIGHUP, signal.SIGHUP, signal.SIGINT, signal.SIGTERM])):
            name, mark = f"stop-{what}.tar.age", self.root / f"mark-{what}"
            process = self.start(name, age=stuck_age(mark))
            self.wait("age starting", mark.exists)
            time.sleep(.5)
            assert list(self.work.glob("plain-*"))
            for number in signals:
                process.send_signal(number)
            self.stopped(what, name, process)

        # A second signal while a slow ``docker rm`` holds up the cleaning that the first one started.
        slow, mark, busy = self.root / "slow", self.root / "mark-slow", self.root / "busy"
        rm = f'[[ $1 != rm || ! -e {slow} ]] || {{ touch {busy}; sleep 2; }}\nexec "$real" "$@"'
        process = self.start("stop-slow.tar.age", docker=rm, age=stuck_age(mark))
        self.wait("age starting", mark.exists)
        slow.touch()
        process.send_signal(signal.SIGTERM)
        self.wait("the cleaning", busy.exists)
        process.send_signal(signal.SIGHUP)
        assert list(self.work.glob("plain-*"))
        self.stopped("second signal while cleaning", "stop-slow.tar.age", process)

        # The first signal while a run without any fault removes its plaintext.
        slow.unlink(), busy.unlink()
        process = self.start("stop-clean.tar.age", docker=rm, age=self.shim("age", f'"$real" "$@" || exit; touch {slow}'))
        self.wait("the cleaning", busy.exists)
        assert list(self.work.glob("plain-*"))
        process.send_signal(signal.SIGTERM)
        self.stopped("first signal while cleaning", "stop-clean.tar.age", process)

        # Killed while age runs: the plaintext stays until the next run.
        name, mark = "kill-age.tar.age", self.root / "mark-kill"
        process = self.start(name, age=stuck_age(mark))
        self.wait("age starting", mark.exists)
        process.kill()
        process.communicate(timeout=30)
        os.kill(int(mark.read_text()), signal.SIGKILL)
        assert list(self.work.glob("plain-*")) and not (self.source / name).exists()
        self.again(name)

        # Killed while pg_basebackup runs: its container goes on writing until the next run, a repeated one included.
        for repeated in (False, True):
            name, kept = f"kill-backup-{repeated}.tar.age", self.rows()
            process = self.start(name, docker='[[ " $* " != *" pg_basebackup "* ]] || set -- "$@" --max-rate=1M\nexec "$real" "$@"')
            self.wait("pg_basebackup writing", lambda: list(self.work.glob("plain-*/base/*/*")))
            process.kill()
            process.wait(timeout=30)
            assert self.helpers() and list(self.work.glob("plain-*")) and self.rows() == kept
            if repeated:
                code, body = self.take()
                assert code == 0 and body["status"] == "replayed" and self.rows() == kept
                assert not list(self.work.glob("plain-*")) and not self.helpers()
            else:
                self.again(name)
