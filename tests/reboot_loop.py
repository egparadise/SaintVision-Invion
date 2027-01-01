"""Disposable Linux only. Format regular scratch images, never a host device."""
import os
import subprocess
import secrets
import sys
from pathlib import Path

from node_host_boot import pin, docker_action
from node_fixed_host import inspect_target

SLOT = "node2"


def cmd(*args):
    return subprocess.check_output(args, text=True, timeout=25).strip()


class Disk:
    def __init__(self, config, worker, tmp):
        assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
        assert os.environ["GITHUB_REF"] == "refs/heads/ci/codex/reboot-loop"
        assert os.getuid() == 0 and not list(config.iterdir())
        self.config, self.worker = config, worker
        self.image, self.alt = tmp/"original.img", tmp/"other.img"
        for image in (self.image, self.alt):
            with image.open("xb") as f:
                f.truncate(192*1024*1024)
            cmd("mkfs.ext4", "-q", "-F", image)
        self.dev = self.attach(self.image)
        self.mount(self.dev)
        (config/"lost+found").rmdir()

    def attach(self, image):
        return cmd("losetup", "--find", "--show", image)

    def mount(self, dev):
        cmd("mount", "-t", "ext4", "-o", "nodev,nosuid", dev, self.config)

    def swap(self, phase, negative=False):
        folders = [self.config, self.config/"state", self.config/"state/journal"]
        before = [p.stat() for p in folders]
        binding = [(self.worker/n).read_bytes() for n in ("fixed-host.json","fixed-host.sig")]
        host,_ = inspect_target(self.worker)
        if "journalObject" in host and phase != "founding-before-start":
            from node_fixed_relocation import snapshot
            checkpoint = snapshot(folders[1])
            assert checkpoint["objects"] == [host[k+"Object"] for k in ("config","state","journal")]
            assert "device" not in checkpoint
        cmd("umount", self.config)
        spare = self.attach(self.alt)
        assert spare != self.dev
        cmd("losetup", "-d", self.dev)
        if negative:
            self.reject("empty")
            self.mount(spare)
            for p in folders[1:]:
                p.mkdir(mode=0o700)
                os.chown(p,1000,1000)
            for p in folders:
                marker = p/".sv-founding-id"
                marker.write_bytes(secrets.token_bytes(32))
                marker.chmod(0o400)
            self.reject("other-volume")
            cmd("umount", self.config)
        cmd("losetup", "-d", spare)
        import time
        cmd("udevadm", "settle", "--timeout=10")
        for attempt in range(50):
            result = subprocess.run(["losetup", spare, self.image], capture_output=True, timeout=10)
            if not result.returncode:
                break
            if b"Device or resource busy" not in result.stderr or attempt == 49:
                result.check_returncode()
            time.sleep(.1)
        self.dev = spare
        print("REBOOT device",phase, self.dev,os.stat(spare).st_rdev,flush=True)
        self.mount(self.dev)
        print("REBOOT stats", [(st.st_dev,st.st_ino,p.stat().st_dev,p.stat().st_ino) for p,st in zip(folders,before)],flush=True)
        assert all(p.stat().st_dev != st.st_dev and p.stat().st_ino == st.st_ino
                   for p,st in zip(folders,before))
        assert binding == [(self.worker/n).read_bytes() for n in ("fixed-host.json","fixed-host.sig")]
        if "journalObject" in host and phase != "founding-before-start":
            assert snapshot(folders[1]) == checkpoint
        print("REBOOT",phase,before[0].st_dev,"->",self.config.stat().st_dev,"same inodes and binding",file=sys.stderr,flush=True)
        if negative:
            for p in folders:
                marker = p/".sv-founding-id"
                data = marker.read_bytes()
                try:
                    marker.write_bytes(bytes([data[0]^1])+data[1:])
                    self.reject("marker-"+p.name)
                finally:
                    marker.write_bytes(data)

    def reject(self, name):
        try:
            inspect_target(self.worker)
        except (ValueError, RuntimeError, OSError) as exc:
            print("REBOOT refused",name,type(exc).__name__,flush=True)
        else:
            raise AssertionError(name)

    def restart(self, linux, phase):
        cid = linux.live[SLOT][0]
        facts,_ = pin(self.worker,None)
        assert facts["container"] == cid
        docker_action("stop",cid)
        self.swap(phase, phase=="closed" and os.environ["EXPECT_MARKERS"]=="1")
        if os.environ["EXPECT_MARKERS"]=="0":
            import pytest
            with pytest.raises((ValueError,RuntimeError), match="configured source identity changed"):
                pin(self.worker,None)
            assert cmd("docker","inspect","-f","{{.State.Status}}",cid)=="exited"
            print("REBOOT BASELINE confirmed refusal on changed device alone",flush=True)
            return False
        assert pin(self.worker,None)[0] == facts
        docker_action("start",cid)
        linux.floor(SLOT,secrets.token_hex(32))
        assert pin(self.worker,None)[0] == facts
        print("REBOOT resumed",phase,flush=True)
        return True
