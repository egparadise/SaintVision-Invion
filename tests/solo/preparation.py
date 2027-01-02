import re,shlex
from continuity import require as need
BASE="6d33bc7117cb51c2d1932ff6a769c3e3c17df3dc"
def render(raw,**args):
    def sub(m):
        key=m[1]
        if key not in args and m[0].endswith("=''"): return m[0]
        need(key in args,"missing field "+key)
        v=str(args.pop(key))
        need(v and not re.search(r"[\x00\r\n<>]",v),"field "+key)
        return key+"="+shlex.quote(v)
    s=re.sub(r"\b([A-Z][A-Z0-9_]*)='(?:<[^'\n]+>|)'",sub,raw)
    need(not args and "{{C19_" not in s,"unbound value")
    return s
