set -eu
probe=$(sudo mktemp -d /var/lib/fixture-attrs-XXXXXX)
sudo chown root:fixturewatch "$probe"
sudo chmod 0750 "$probe"
sudo install -m 0660 -o root -g fixturewatch /dev/null "$probe/test"
sudo chattr +a "$probe/test"
sudo -u fixturewatch sh -c 'echo ok >> "$1"' sh "$probe/test"
if sudo -u fixturewatch truncate -s 0 "$probe/test"; then exit 1; fi
if sudo -u fixturewatch unlink "$probe/test"; then exit 1; fi
sudo lsattr "$probe/test"
