"""Read two realm totals through the existing NB-200t HTTPS login."""
import json,os,re,subprocess,sys
def need(ok):
    if not ok:raise ValueError
def run(*args):
    return subprocess.run(['docker',*args],stdin=subprocess.DEVNULL,check=True,timeout=90,capture_output=True).stdout
def main(site,realm_id,master,expected):
    cid=os.environ['IDP_ID']
    host=os.environ['S0_LOGIN_HOST']
    need(os.environ['S0_LOGIN_ID']==cid and re.fullmatch('[a-f0-9]{64}',cid))
    need(os.environ['S0_LOGIN_PORT']=='8443' and re.fullmatch(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',host))
    need(site!='master' and re.fullmatch('[A-Za-z0-9_-][A-Za-z0-9_.-]*',site) and realm_id)
    def state():
        out=run('inspect','--type','container','-f','{{.Id}} {{.State.Running}} {{.State.StartedAt}}',cid).decode().split()
        need(len(out)==3 and out[:2]==[cid,'true'])
        return out[2]
    def read(name,path,*args):
        return json.loads(run('exec',cid,'/opt/keycloak/bin/kcadm.sh','get',path,'--server','https://'+host+':8443','--realm','master','-r',name,*args))
    def one():
        realms=read('master','realms','--fields','id,realm')
        need(len(realms)==2 and {r['realm'] for r in realms}=={'master',site})
        need(any(r['realm']==site and r['id']==realm_id for r in realms))
        result=[]
        for name in ('master',site):
            users=read(name,'users/count')
            need(type(users)==int and users>=0)
            ids=set()
            for i in range(0,100000,100):
                page=read(name,'clients','-q','first='+str(i),'-q','max=100','--fields','id')
                need(isinstance(page,list) and len(page)<=100)
                for r in page:
                    need(r['id'] and r['id'] not in ids)
                    ids.add(r['id'])
                if len(page)<100:break
            else:raise ValueError
            flows=read(name,'authentication/flows','--fields','id')
            need(isinstance(flows,list) and flows and ids)
            result.append(f'{users},{len(ids)},{len(flows)}')
        return result
    start=state()
    first=one()
    need(first==one() and start==state())
    print('MASTER',first[0],'SITE',first[1])
    need(first==[master,expected])
    print('REALM_COUNTS_OK')
if __name__=='__main__':
    try:main(*sys.argv[1:])
    except Exception:sys.exit('STOP REALM_COUNTS')
