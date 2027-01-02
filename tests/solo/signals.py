from s5_s8 import db,need

def restart(x):
    c=x.c
    need(x.stopped() and 's12_restart_at' not in c,'server state')
    (at,),=db(c,'SELECT clock_timestamp()')
    x.pc5_engine('start')
    c['s12_restart_at']=at
    c['db_log']('CHECK_S12_NODE5_RESTART')

def fresh(x):
    c=x.c
    at=c['s12_restart_at']
    rows=db(c,"""SELECT node_id FROM inv.nodes WHERE tenant_id=%s AND status='online'
           AND heartbeat_at>%s AND probe_started_at>%s""",c['tenant'],at,at)
    ids=[x.doc['members']['node'+str(i)]['id'] for i in range(1,6)]
    c['db_log']('DIAG_FRESH',[int((k,) in rows) for k in ids])
    need(len(rows)==5 and {k for k, in rows}==set(ids),'five new signals')
    c['db_log']('CHECK_S13_FIVE_FRESH')
