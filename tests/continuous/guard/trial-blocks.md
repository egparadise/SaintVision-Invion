# Blocks used only to try the guard. They follow the shape of the field blocks.

### NB-T0

```bash
start() { set -euo pipefail; trap 'echo "종료 코드 $?"' EXIT; }
```

### NB-901 (makes one file)

```bash
( start || exit; umask 077
OUT='<새 폴더의 절대 경로>'
mkdir -m 0700 -- "$OUT"
echo made >"$OUT/made"
)
```

### NB-902 (asks a person, then writes)

```bash
( start || exit; umask 077
OUT='<NB-901의 폴더>'
read -r -p '이어서 하려면 GO 를 적으세요: ' WORD </dev/tty
[ "$WORD" = GO ]
echo again >"$OUT/again"
)
```

### NB-903 (makes a database account)

```bash
( start || exit
docker exec trial-postgres psql -Xqw -U postgres -v ON_ERROR_STOP=1 -c "CREATE ROLE block_made NOLOGIN; CREATE TABLE kept(n int); INSERT INTO kept VALUES (1)"
)
```

### NB-904 (only looks)

```bash
( start || exit
test -d /etc
)
```
