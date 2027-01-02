"""Check the independent release authorization before build and immediately before upload."""
import hashlib,json,os,re,subprocess as sp,sys,tempfile
from pathlib import Path
REPO="egparadise/SaintVision-Invion"
REF="refs/heads/ci/codex/backend-once"
APPROVAL="refs/heads/ci/codex/backend-authorization"
FILE=".github/workflows/backend-once.yml"
def need(value):
    if not value:raise ValueError("release authorization refused")
def git(*args):
    return sp.check_output(["git",*args],stderr=sp.DEVNULL).decode().strip()
def approve(env,event,parent,head,parents,diff,receipt,prior):
    need(env["GITHUB_RUN_NUMBER"]==env["GITHUB_RUN_ATTEMPT"]=="1" and env["GITHUB_EVENT_NAME"]=="push")
    need(env["GITHUB_REPOSITORY"]==event["repository"]["full_name"]==REPO and env["GITHUB_REF"]==event["ref"]==REF)
    need(env["GITHUB_WORKFLOW_REF"]==REPO+"/"+FILE+"@"+REF)
    need(event["created"] is True and event["deleted"] is False and event["forced"] is False and event["before"]=="0"*40)
    need(re.fullmatch("[0-9a-f]{40}",head) and re.fullmatch("[0-9a-f]{40}",parent))
    need(event["after"]==env["GITHUB_SHA"]==env["GITHUB_WORKFLOW_SHA"]==head)
    need(parents==head+" "+parent and diff=="A\t"+FILE)
    commit,body=receipt
    need(re.fullmatch("[0-9a-f]{40}",commit) and body=="APPROVE "+head+"\n")
    need(prior is None or prior==receipt)
def main(stage,parent):
    need(stage in ("before","after"))
    head=git("rev-parse","HEAD")
    parents=git("rev-list","-1","--parents","HEAD")
    diff=git("diff","--name-status",parent,head)
    need(not git("status","--porcelain"))
    with tempfile.TemporaryDirectory() as temp:
        git("init","--bare",temp)
        git("-C",temp,"fetch","--no-tags","--depth=1","https://github.com/"+REPO+".git",APPROVAL)
        commit=git("-C",temp,"rev-parse","FETCH_HEAD")
        body=sp.check_output(["git","-C",temp,"show",commit+":authorization.txt"]).decode("ascii")
    record=Path(os.environ["RUNNER_TEMP"])/"approval-once.json"
    prior=None if stage=="before" else json.loads(record.read_bytes())
    if stage=="after":need(isinstance(prior,list))
    approve(os.environ,json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes()),parent,head,parents,diff,[commit,body],prior)
    if stage=="before":
        with record.open("x") as f:json.dump([commit,body],f)
    print("RELEASE_AUTHORIZED",stage,commit,head)
if __name__=="__main__":main(*sys.argv[1:])
