"""Test the PC3 block with a synthetic ledger, not a live cluster."""
import hashlib, json, sys, re, os, ast, time, secrets, select
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
HERE = Path(__file__).resolve().parent
source = (HERE / 'NB-320.bash').read_text(encoding='utf8').split("<<'PY'")[1].split('\n',1)[1].split('\nPY\n')[0]
compile(source,'NB-320','exec')
def digest(b): return hashlib.sha256(b).hexdigest()
def require(ok, why):
    if not ok: raise ValueError(why)
NODE = re.compile(r'nod_[0-9A-HJKMNP-TV-Z]{26}\Z')
slots = ['node'+str(i) for i in range(1,6)]
nodes = {s:'nod_'+str(i)*26 for i,s in enumerate(slots,1)}
state = dict(tenantId='tenant',epoch='epoch')
scope = dict(nodes=nodes,tenant='tenant',epoch='epoch')
def install(text,names):
    for fn in ast.parse(text).body:
        if isinstance(fn,ast.FunctionDef) and fn.name in names:
            exec(compile(ast.Module([fn],type_ignores=[]),'from-block','exec'),globals())
install(source,{'run','roster'})
def unique(pairs):
    require(len(dict(pairs))==len(pairs),'duplicate')
    return dict(pairs)
def fence(*args): pass
def recorded_departure(conn, raw, sigs, applied, **kw):
    require(sigs=='verified','signature')
    return json.loads(raw)
product=HERE.parents[1]/'tools/node_renewal_survivors.py'
if not product.exists():
    import subprocess
    product=HERE/'product-source.txt'
    product.write_bytes(subprocess.check_output(['git','show','825de23c:tools/node_renewal_survivors.py']))
assert product.exists()
if product.exists():
    sys.modules['node_transition_approval']=SimpleNamespace(unique=unique)
    install(product.read_text(encoding='utf8'),{'history'})
    print('Product history loaded, synthetic connection and signature verdict')
def validate_inventory(conn,pilot,path,state,records):
    require(case!='inventory','inventory')
    return conn.active
class Fixture:
    def __init__(self,slot):
        self.node=nodes[slot]
        self.active=set(nodes.values())-{self.node}
    def configured_nodes(self,state):
        return [dict(nodeId=n,credentialRevoked=n==self.node and case!='marker') for n in nodes.values()]
    def _canonical_json(self,a):return json.dumps(a).encode()
    def execute(self,sql,args):
        if 'inv.node_channels' in sql:
            self.rows=[(x,) for x in sorted(self.active)]
            if case=='channel': self.rows.pop()
        else:
            assert 'inv.renewal_departures' in sql and 'inv.renewal_departure_closures' in sql
            self.rows=[]
            for n in ([] if case=='none' else [self.node,nodes['node1']] if case=='two' else [self.node]):
                num=len(self.rows)+1
                prior=self.rows[-1][3] if self.rows else None
                doc=dict(removedNodeId=n,tenant='tenant',epoch='epoch',generation=num,previousApprovalSHA256=prior,
                         authorization='id',batchSHA256=digest(b'manifest'),originalCommitSHA256='prev',revokedVersion=3)
                raw=json.dumps(doc).encode()
                arc=json.dumps(dict(departureApprovalSHA256=digest(raw),batchManifest='manifest')).encode()
                self.rows.append((raw,'bad' if case=='signature' else 'verified',0,digest(raw),'id',doc['batchSHA256'],
                                  'prev',n,3,num,prior,None if case=='open' else arc,'bad' if case=='archive' else digest(arc)))
        return self
    def fetchall(self):return self.rows
def current():
    global calls
    calls+=1
    f=Fixture('node1' if case=='changed' and calls==2 else slot)
    return roster(f,f,None,state,dict(scope,epoch='wrong') if case=='epoch' else scope)
fixtures={}
for i,slot in enumerate(slots,1):
    text=' '.join([slot,nodes[slot],'a'*32,*nodes.values()])
    ticket='CLOCK_ROSTER '+ ' '.join(text.split()[:3])+' '+digest(text.encode())[:32]
    reply='CLOCK_RETURN '+digest(('checked '+text).encode())[:32]
    fixtures[slot]=dict(ticket=ticket,reply=reply)
    if not product.exists(): continue
    import io, contextlib
    for case in ['ok','open','none','two','signature','archive','marker','channel','epoch','inventory','incident','changed','reply','expired']:
        if slot!='node5' and case!='ok':continue
        calls=0
        lines=iter([nodes['node1'] if case=='incident' else nodes[slot], 'bad' if case=='reply' else reply])
        tty=SimpleNamespace(readline=lambda:next(lines))
        out=io.StringIO()
        with contextlib.redirect_stdout(out),patch.object(secrets,'token_hex',return_value='a'*32),patch.object(select,'select',return_value=([tty],[],[])),patch.object(time,'monotonic',side_effect=[0,301 if case=='expired' else 5]):
            try:run(tty)
            except ValueError:
                assert case!='ok' and 'CLOCK_OK' not in out.getvalue()
            else:
                assert case=='ok' and calls==2 and ticket in out.getvalue() and 'CLOCK_OK 4 '+slot in out.getvalue()
        print('LEDGER_PASS',slot,case)
(HERE/'inputs.json').write_text(json.dumps(fixtures),encoding='ascii')
