import hashlib,re,shlex,base64
B64="B64"
WIN="WIN"
def require(x):
    if not x: raise ValueError('check')

def digest(data): return hashlib.sha256(data).hexdigest()

def validate(s,v):
    require(type(v)==str and 0<len(v)<=s['limit'])
    require(re.fullmatch(r'[A-Za-z0-9_./:+\\=-]+',v) and re.fullmatch(s['pattern'],v))
    require(not any(x in ('.','..') for x in re.split(r'[/\\]',v)))
    if s['pattern']==B64:
        require(base64.b64encode(base64.b64decode(v,validate=True)).decode()==v)
    if s['pattern']==WIN:require(not any(x.endswith('.') for x in v.split('\\')))
    if s['name']=='CP_PORT':require(int(v)<=65535)

def restore(raw,done,edits):
    for i,j,start,end in reversed(edits):
        done=done[:i]+raw[start:end]+done[j:]
    require(done==raw)

def fill(rec,values):
    raw=rec['raw'].encode()
    require(digest(raw)==rec['sha'] and slots(rec['id'],raw)==rec['slots'] and len(rec['slots'])==rec['count'])
    require(not rec['manual'] and set(values)=={s['name'] for s in rec['slots']})
    pos=0; out=b''; edits=[]
    for s in rec['slots']:
        v=values[s['name']]
        validate(s,v)
        a,b=s['start'],s['end']
        require(pos<=a<b<=len(raw))
        out+=raw[pos:a]
        token=(shlex.quote(v) if rec['shell']=='bash' else "'"+v+"'").encode()
        edits.append((len(out),len(out)+len(token),a,b))
        out+=token;pos=b
    out+=raw[pos:]
    require(not re.search(rb'<[A-Za-z0-9_.\x80-\xff][^<>\n]*>',out) and b'{{C19' not in out)
    restore(raw,out,edits)
    return out
