"""Give the disposable observer an interface on the synthetic five-role LAN."""
import json,subprocess
from job_channels import hosted
from s5_s8 import need

def join(c):
    hosted()
    def docker(*args):
        return subprocess.check_output(['docker',*args],stderr=subprocess.DEVNULL,text=True,timeout=20).strip()
    def networks(name):
        return json.loads(docker('inspect','-f','{{json .NetworkSettings.Networks}}',name))
    target='saintvision-observer'
    name='trial-fleet'
    lan=docker('network','inspect','-f','{{.Id}}',name)
    need(lan and docker('network','inspect','-f','{{(index .IPAM.Config 0).Subnet}}',name)=='198.51.100.0/24','trial LAN')
    for i in (1,2,4,5):
        row=networks(c['machines'].ids['pc'+str(i)])[name]
        need(row['NetworkID']==lan and row['IPAddress']=='198.51.100.'+str(10+i),'trial role LAN')
    cid=docker('inspect','-f','{{.Id}}',target)
    old=networks(cid)
    need(len(old)==1 and name not in old and docker('inspect','-f','{{index .Config.Labels "com.docker.compose.service"}}',cid)=='observer','observer identity')
    docker('network','connect',name,cid)
    now=networks(cid)
    need(set(now)==set(old)|{name} and now[name]['NetworkID']==lan and
         all(now[k]['NetworkID']==v['NetworkID'] and now[k]['IPAddress']==v['IPAddress'] for k,v in old.items()),'observer LAN')
    c['db_log']('CHECK_SYNTHETIC_OBSERVER_LAN')
