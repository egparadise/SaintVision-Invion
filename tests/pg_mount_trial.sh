set -euo pipefail
# Empty installation slots in this disposable mount namespace, preserving the runner files.
tmp=$(mktemp -d)
for target in /usr/bin /usr/lib/postgresql/16/bin; do
  mirror="$tmp$target"
  mkdir -p "$mirror"
  find "$target" -mindepth 1 -maxdepth 1 ! -name pg_dump -exec cp -al -t "$mirror" -- {} +
  mount --bind "$mirror" "$target"
done
export PYTHONPATH="$PWD/tools:$PWD/src:$PWD/deploy/lan:$PWD/services/control-plane/src"
export PYTHONDONTWRITEBYTECODE=1
"$1" tests/pg_archive_trial.py
