import sys,json,uuid,time
BASE='/fixture'
def manager(cfg):return [sys.executable,__file__]
def floor(node,nonce):
    import renewal_relay as r
    f=dict.fromkeys(r.DIGESTS,'1'*64)
    f.update(schemaVersion='saintvision-node-peer-policy-floor:3',tenantId=str(uuid.uuid4()),nodeId=node,recoveryEpoch=str(uuid.uuid4()),observedAt=int(time.time()),peerPolicyVersion=1,journalUID=1000,nodeSignature='1'*128,servingPID=1,plainServingProcess=True,nonce=nonce)
    return f
if __name__=='__main__':
    if sys.argv[1]=='renew':sys.exit(0)
    sys.stdout.buffer.write(json.dumps(floor('nod_'+'5'*26,sys.argv[-1]),sort_keys=True,separators=(',',':')).encode()+b'\n')
