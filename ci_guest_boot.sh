#!/usr/bin/env bash
# Disposable Linux guest: check the same Docker restart policy across a kernel reboot.
set -euo pipefail
wd=$(mktemp -d)
cd "$wd"
sudo apt-get -qq update
sudo apt-get -qq install -y --no-install-recommends qemu-system-x86 qemu-utils busybox-static
curl --location --retry 2 --fail --silent --show-error https://stable.release.flatcar-linux.net/amd64-usr/4757.2.6/flatcar_production_qemu_image.img.bz2 -o disk.bz2
echo '31535162f50238dc5bfa9399dc84795cd94077173bcc53385d5d7aa5e1ac5c536044e85eccb0b053fb6200c74f5f66d8eb80a2da960650ceb406fb0337c0a922  disk.bz2' | sha512sum -c -
bzip2 -df disk.bz2
ssh-keygen -q -t ed25519 -N '' -f key
python3 - <<'PY'
import json,pathlib
c={"ignition":{"version":"3.3.0"},"passwd":{"users":[{"name":"core","sshAuthorizedKeys":[pathlib.Path("key.pub").read_text().strip()]}]}}
pathlib.Path("config.ign").write_text(json.dumps(c))
PY
cpu=max
accel=tcg
if sudo test -c /dev/kvm; then accel=kvm; cpu=host; fi
sudo qemu-system-x86_64 -accel "$accel" -cpu "$cpu" -m 2048 -smp 2 -drive file=disk,if=virtio -display none -serial file:console.log -daemonize -pidfile fixture.pid -nic user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2228-:22 -fw_cfg name=opt/org.flatcar-linux/config,file=config.ign
trap 'sudo kill "$(cat fixture.pid)" || true' EXIT
guest=(ssh -T -i key -p 2228 -o ConnectTimeout=3 -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$wd/known" core@127.0.0.1)
boot=
for _ in {1..180}; do
    boot=$("${guest[@]}" cat /proc/sys/kernel/random/boot_id 2>/dev/null) && break
    sleep 2
done
test -n "$boot"
mkdir -p root/bin
cp /usr/bin/busybox root/bin/
tar -C root -cf - . | "${guest[@]}" sudo docker import - fixture-base >/dev/null
"${guest[@]}" 'set -e; sudo docker run -d --name fixture-source --restart=always fixture-base /bin/busybox sleep 3600 >/dev/null; sudo docker update --restart=no fixture-source >/dev/null; sudo docker stop -t 1 fixture-source >/dev/null; test "$(sudo docker inspect -f "{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}" fixture-source)" = "exited no"'
"${guest[@]}" sudo systemctl reboot || true
for _ in {1..180}; do
    second=$("${guest[@]}" cat /proc/sys/kernel/random/boot_id 2>/dev/null) || second=
    if test -n "$second" && test "$second" != "$boot"; then break; fi
    sleep 2
done
test -n "$second"
test "$second" != "$boot"
"${guest[@]}" 'set -e; sudo systemctl start docker; test "$(sudo docker inspect -f "{{.State.Status}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}" fixture-source)" = "exited 0 no"'
echo "GUEST_KERNEL_REBOOT_CONFIRMED SOURCE_EXITED_PID_ZERO_RESTART_NO"

