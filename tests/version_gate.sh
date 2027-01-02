for tool in /usr/lib/postgresql/16/bin/pg_dump /usr/bin/{psql,pg_dump,pg_dumpall,pg_restore,pg_isready}; do
    v=$(LC_ALL=C "$tool" --version) || exit 2
    [[ $v == *" (PostgreSQL) 16."* ]] || exit 2
    if [[ $tool == /usr/bin/* ]]; then
        [[ $(type -t "${tool##*/}") == file && $(readlink -e "$(type -P "${tool##*/}")") == "$(readlink -e "$tool")" ]] || exit 2
    fi
done
echo PG16_CLIENT_READY
