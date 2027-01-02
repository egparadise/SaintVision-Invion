import re,shlex
def need(ok, label):
    if not ok:
        raise RuntimeError(label)
def pin(p):
    need(p.is_file() and not p.is_symlink(), "missing file")
    from hashlib import file_digest
    with p.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()
def render(raw, **values):
    def sub(m):
        if m[0].endswith("=''") and m[1] not in values:
            return m[0]
        v = str(values.pop(m[1]))
        need(v and not re.search(r"[\r\n\x00]",v), "blank input")
        return m[1]+"="+shlex.quote(v)
    result = re.sub(r"\b([A-Z][A-Z0-9_]*)='(?:<[^'\n]+>)?'", sub, raw)
    need(not values and "'<" not in result and "{{C19" not in result, "unfilled block")
    return result
