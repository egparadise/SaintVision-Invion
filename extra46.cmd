set -eu
sudo install -d -m 0700 /var/backups/fixture-status
backup=$(sudo mktemp /var/backups/fixture-status/location-XXXXXX)
sudo install -m 0600 -o root -g root ./fixture.conf "$backup"
sudo nginx -t
