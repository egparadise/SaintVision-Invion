from once import *
def test():
    a,b,h="a"*40,"b"*40,"c"*40
    env=dict(GITHUB_RUN_NUMBER="1",GITHUB_RUN_ATTEMPT="1",GITHUB_EVENT_NAME="push",GITHUB_REPOSITORY=REPO,GITHUB_REF=REF,
             GITHUB_WORKFLOW_REF=REPO+"/"+FILE+"@"+REF,GITHUB_SHA=b,GITHUB_WORKFLOW_SHA=b)
    event=dict(repository=dict(full_name=REPO),ref=REF,created=True,deleted=False,forced=False,before="0"*40,after=b)
    rec=[h,"APPROVE "+b+"\n"]
    data=dict(env=env,event=event,parent=a,head=b,parents=b+" "+a,diff="A\t"+FILE,receipt=rec,prior=rec)
    approve(**data)
    approve(**dict(data,prior=None))
    cases=[dict(env=dict(env,**{k:v})) for k,v in [("GITHUB_RUN_NUMBER","2"),("GITHUB_RUN_ATTEMPT","2"),("GITHUB_WORKFLOW_SHA",a),("GITHUB_REF","other"),("GITHUB_SHA",a),("GITHUB_WORKFLOW_REF","other"),("GITHUB_REPOSITORY","other")]]
    cases.extend(dict(event=dict(event,**{k:v})) for k,v in [("before",a),("after",a),("forced",True),("deleted",True),("created",False)])
    cases.extend([dict(prior=[a,rec[1]]),dict(receipt=[h,"APPROVE "+a+"\n"]),dict(parents=b+" "+a+" "+h),dict(diff="M\t"+FILE)])
    for change in cases:
        try:approve(**dict(data,**change))
        except ValueError:continue
        raise AssertionError("accepted unauthorized run")
    print("ONCE_OK",len(cases))
if __name__=="__main__":test()
