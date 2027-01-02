"""Synthetic only. No signing, file selection, clock override or transport."""
import json, math, re
from dataclasses import dataclass
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from node_transition_approval import require, unique
from node_first_release_signing import review
import node_finalization_release as release
from pc5_match import match

def utc():
    return datetime.now(timezone.utc)

def stamp(s):
    t=datetime.fromisoformat(s)
    require(t.tzinfo==timezone.utc,'UTC')
    return t

@dataclass(frozen=True)
class Checked:
    slot:str
    node:str
    request:bytes
    full:str
    nonce:str
    until:datetime
    scope:tuple
    def seconds(self):
        return math.floor((self.until-utc()).total_seconds())
    def display(self):
        return f'\n********  {self.slot}  {self.node}  남은 시간 {self.seconds()}초  ********\n'
    def before_sign(self):
        require(self.seconds()>=(120 if self.nonce else 60),'sign margin')

def inspect_request(raw,independent,slot,prepared,armed,*,boot_start=None):
    require(isinstance(raw,bytes) and len(raw)<=65536,'bytes')
    full=sha256(raw).hexdigest()
    require(full==independent,'independent full digest')
    boot=boot_start is not None
    require(re.fullmatch('node[1-4]' if boot else 'node[1-5]',slot) and prepared['slot']==slot,'slot')
    scope=prepared['scope']
    require(armed.tzinfo==timezone.utc and armed<=utc(),'start')
    if boot:
        grant=json.loads(raw,object_pairs_hook=unique)
        require(release.canonical(grant)+b'\n'==raw and
                set(grant)=={'purpose','target','observed','expires'} and
                grant['purpose']=='saintvision/node-host-boot/v1','boot format')
        require(release.canonical(grant['target'])+b'\n'==prepared['original'] and
                all(grant['target'][k]==scope[k] for k in ('container','node','epoch','tenant')),'boot target')
        end=stamp(grant['expires'])
        observed=stamp(grant['observed'])
        require(boot_start.tzinfo==timezone.utc and boot_start<=armed and
                boot_start<=observed<=utc() and observed<end<=observed+timedelta(seconds=315) and
                armed-timedelta(seconds=5)<=end-timedelta(seconds=300)<=utc()+timedelta(seconds=5),'boot time')
        end=min(end,boot_start+timedelta(minutes=15))
        nonce=''
    else:
        grant,_,_=review(raw,independent)
        release.validate_scope(scope)
        release.check_terms(grant,scope)
        require(grant['purpose']==release.PURPOSE and grant['controlCommit']==prepared['commit'],'commit')
        require(stamp(grant['verifiedAt'])>=armed-timedelta(seconds=5),'old request')
        nonce=grant['nonce']
        require(nonce==prepared['publisher_nonce'] and nonce not in prepared['spent'],'nonce')
        end=stamp(grant['expires'])
    c=Checked(slot,scope['node'],raw,full,nonce,end,tuple(sorted(scope.items())))
    c.before_sign()
    return c

def numbered(full):
    require(re.fullmatch('[0-9a-f]{64}',full),'full display')
    return '\n'.join(f'{i+1}  {full[8*i:8*i+8]}' for i in range(8))

def human_check(c,name,screen):
    require(name==c.slot and screen==c.full[:8]+c.full[-8:],'screen')
    c.before_sign()

def check_publication(c,raw,signature,pem,pin):
    require(c.nonce and c.seconds()>0,'publication expired or boot')
    nonce=match(c.request,c.full,dict(c.scope),raw,signature,pem,pin)
    require(nonce==c.nonce and c.seconds()>0,'publication mismatch')
    return nonce
