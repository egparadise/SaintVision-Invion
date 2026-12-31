set -eu
test ! -e /var/lib/fixture-independent
sudo useradd --system --no-create-home --shell /usr/sbin/nologin fixturewatch
sudo install -d -o root -g fixturewatch -m 0750 /var/lib/fixture-independent
for f in checks.jsonl crls.jsonl; do
  sudo install -o root -g fixturewatch -m 0660 /dev/null "/var/lib/fixture-independent/$f"
  sudo chattr +a "/var/lib/fixture-independent/$f"
  sudo lsattr "/var/lib/fixture-independent/$f" | awk '$1 !~ /a/ {exit 1}'
done
sudo install -d -o fixturewatch -g www-data -m 2750 /var/lib/fixture-public
sudo install -d -o root -g fixturewatch -m 0750 /etc/fixture-independent
sudo -u fixturewatch test ! -w /var/lib/fixture-independent
sudo -u www-data test ! -w /var/lib/fixture-public
sudo -u www-data test ! -r /var/lib/fixture-independent/crls.jsonl
