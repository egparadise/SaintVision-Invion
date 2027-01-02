"""Failure-only diagnostics. Keep the original Playwright assertion and deadline."""
import re
from s5_s8 import db

LABELS=('online','unknown','offline','lost','draining','quarantined','retired','degraded','enrolling','active')
def code(value):
    word=value.strip().lower()
    return LABELS.index(word) if word in LABELS else -1

def report(x,page,node):
    c=x.c
    ids=[x.doc['members']['node'+str(i)]['id'] for i in range(1,6)]
    def record(tag,read):
        try:
            values=read()
            assert type(values)==list and all(type(v)==int for v in values)
            c['db_log'](tag,values)
        except Exception:
            try:c['db_log'](tag,[-99])
            except Exception:pass
    record('DIAG_SLOT',lambda:[ids.index(node)+1])
    def ui():
        values=page.locator('[data-testid^="node-status-badge-"]').evaluate_all(
            "els => els.map(e=>[e.dataset.testid.slice('node-status-badge-'.length),e.textContent.trim()])")
        results=[len(values)]
        for target in ids:
            rows=[code(v) for k,v in values if k==target]
            results.append(rows[0] if len(rows)==1 else -2 if not rows else -3)
        return results
    record('DIAG_BADGES',ui)
    def signals():
        rows=db(c,"""SELECT node_id,status::text, heartbeat_at IS NOT NULL,
              heartbeat_at BETWEEN now()-interval '15 seconds' AND now(),
              probe_started_at IS NOT NULL FROM inv.nodes WHERE tenant_id=%s""",c['tenant'])
        result=[len(rows)]
        for target in ids:
            found=[(code(s),int(h),int(bool(recent)),int(probe)) for k,s,h,recent,probe in rows if k==target]
            result.extend(found[0] if len(found)==1 else [-2]*4)
        return result
    record('DIAG_DB_SIGNALS',signals)
    for i,target in enumerate(ids,1):
        def inspect():
            pc='pc'+str(i)
            assert re.fullmatch("nod_[0-9A-HJKMNP-TV-Z]{26}",target)
            state=x.call(pc,"set -o pipefail; docker ps -aq --no-trunc | xargs -r docker inspect -f '{{range .Args}}{{if eq . \"TARGET\"}}{{$.State.Status}} {{$.RestartCount}}{{end}}{{end}}'".replace('TARGET',target))
            found=[]
            for line in state.splitlines():
                if not line.strip():continue
                status,restarts=line.split()
                found.append([int(status=='running'),int(restarts)])
            return [len(found)]+(found[0] if len(found)==1 else [])
        record('DIAG_CONTAINER_'+str(i),inspect)
