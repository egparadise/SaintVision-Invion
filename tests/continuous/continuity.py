"""Checks for the single-job synthetic run. No secrets or raw output in exceptions."""
import re,hashlib
from datetime import datetime,timezone,timedelta
from pathlib import Path
def require(ok,why):
    if not ok:raise ValueError(why)
def stamp(t):
    v=datetime.fromisoformat(t.replace('Z','+00:00'))
    require(v.utcoffset()==timedelta(0),'UTC required')
    return v
def validate_shutdown(rc,out,block,baseline,observed):
    patterns={'213':r'WAL_STATS_SHORT [0-9]+\.[0-9]시간 더 기다려야 합니다',
              '214':r'중단: 하루 WAL 양을 아직 잴 수 없습니다\. 통계가 [0-9]+\.[0-9]시간째입니다\. [0-9]+\.[0-9]시간 더 기다려야 합니다'}
    lines=out.splitlines()
    matches=[s for s in lines if re.fullmatch(patterns[block],s)]
    require(rc==3 and len(matches)==1,'original statistics refusal missing')
    require(set(baseline)=={"system","oid","volume","statsReset"} and baseline==observed and all(baseline.values()),"statistics identity changed")
    stamp(baseline["statsReset"])
    if block=="213":
        rows=[s for s in lines if s.startswith("통계 시작 ")]
        require(len(rows)==1 and re.fullmatch(r"통계 시작 "+re.escape(baseline["statsReset"])+r" 지난 시간 \d+\.\d DB 시작 \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ DB 크기 \d+\.\d\dGiB 쌓인 WAL \d+\.\d\dGiB",rows[0]),"statistics line")
    if block=="214":
        rows=[s for s in lines if s.startswith("단계 ")]
        require(len(rows)==1 and re.fullmatch(r"단계 S1 상태 (?:off|on-after-restart) 통계 \d+\.\d시간 DB 디스크 \d+\.\d\dGiB WAL 디스크 \d+\.\d\dGiB 보관 실패 0건 WAL 디스크가 DB 디스크와 (?:같음|다름)",rows[0]),"capacity line")
        counts=re.findall(r"보관 실패 (\d+)건",out)
        require(counts==["0"] and "DB 디스크 " in out and "WAL 디스크 " in out,"archive state unverified")
    require(not any(re.search(r'WAL_STATS_|CAPACITY_|중단|오류|거절|Traceback|Error|enough[ =]+false|STOP|FAILED',s,re.I) for s in lines if s!=matches[0]),'conflicting statistics result')
def check_before91(saved,now,pc4,approved,instant):
    keys={'system','database','oid','volume','statsReset','epoch','tenant','installation','temporary','history','cp','frozen'}
    require(set(saved)==keys and saved==now and all(type(v) is str and v.strip() for v in saved.values()),'snapshot changed')
    for key in ('installation','temporary','history','cp','frozen'):
        require(re.fullmatch('[a-f0-9]{64}',saved[key]),'bad digest')
    require(saved['oid'].isdigit() and int(saved['oid'])>0 and saved['system'].isdigit(),'DB identity')
    require(saved['frozen']==pc4,'PC4 frozen backup mismatch')
    require(stamp(saved['statsReset'])<=instant,'statistics origin')
    for key,field in [('installation','INSTALL_PIN'),('temporary','TEMP_PIN'),('history','HISTORY_PIN'),('cp','CP_PIN')]:
        require(approved[field]==saved[key],'approval binding')
    require(approved['CP_SECONDS']=='172800' and approved['INSTALL_SECONDS']=='0' and approved['CP_COUNT'] in ('1','2','3'),'issuance guard')
    # The original before91 and candidate ready checks must still follow.
def check_import(plan_time,expiry_list,request,prepared):
    begin=stamp(plan_time)
    require(len(expiry_list)==6 and all(stamp(t)==begin+timedelta(hours=47) for t in expiry_list),'leaf lifetime')
    require(begin<=stamp(request)<=stamp(prepared)<begin+timedelta(hours=43),'overlap deadline')
    require(stamp(prepared)-stamp(request)<timedelta(hours=4),'request expired')

def promote(parts,kit,card,manifest,pc4_result,pin,run,fields):
    """Run NB-229d on the already restored DB. run(script,stdin) returns rc and captured text."""
    import json,shlex
    require(len(parts)==4 and parts[0].endswith("candidate ready CHECK\n"),"229d shape")
    require(re.fullmatch("[a-f0-9]{64}",pin),"manifest pin")
    def restored():
        for f in (manifest,pc4_result,card):
            require(f.is_absolute() and f.resolve(strict=True)==f and f.is_file() and f.stat().st_nlink==1,"untrusted path")
        require(hashlib.sha256(manifest.read_bytes()).hexdigest()==pin,"manifest differs")
        result=json.loads(pc4_result.read_bytes())
        require(result["manifestSha256"]==pin and result["revision"]=="0074_device_withdrawal" and all(result[k] is True for k in ("pinConfirmed","contentMatched","databasePropertiesMatched")),"independent restore")
    def fill(text,value):
        data,count=re.subn(r"'<[^'\n]+>'",lambda m:shlex.quote(str(value)),text)
        require(count==1,"card input")
        return data
    ready="kit="+shlex.quote(str(kit))+"\n"+fill(parts[0],card)
    prefix=ready.removesuffix("candidate ready CHECK\n")
    answer="FROZEN_74_BACKUP_VERIFIED\n"
    def proof(text):
        lines=text.splitlines()
        require(lines.count("S3_BEFORE_91_OK")==1,"before91 missing")
        pins=re.findall(r"(?m)^PRE_MIGRATION_LIST_CONFIRMED ([a-f0-9]{64})$",text)
        require(len(pins)==1 and lines.index("S3_BEFORE_91_OK")<lines.index("PRE_MIGRATION_LIST_CONFIRMED "+pins[0]),"ready proof")
        return pins[0]
    require(manifest.name=="manifest.json" and fields["FROZEN_PIN"]==pin and str(fields["FROZEN_DIR"])==str(manifest.parent),"wrong frozen backup")
    require(all(re.fullmatch("[A-Z][A-Z0-9_]*",k) and not re.search(r"[\r\n\x00]",str(v)) for k,v in fields.items()),"card fields")
    canonical="".join(k+"="+shlex.quote(str(v))+"\n" for k,v in fields.items()).encode()
    digest=hashlib.sha256(canonical).digest()
    require(card.read_bytes()==canonical,"wrong card")
    restored()
    rc,text=run(ready,answer)
    require(rc==0,"ready refused")
    expected=proof(text)
    restored()
    require(hashlib.sha256(card.read_bytes()).digest()==digest,"card changed")
    rc,text=run(prefix+fill(parts[1],expected),answer)
    require(rc==0 and proof(text)==expected and text.splitlines().count("BASE_PROFILE_OK")==1,"upgrade failed, inspect DB before retry")
    return prefix

def move74(blocks,targets,perform,observe,transition):
    """NB-229a-c. Targets hold paths only. Each target gets its own shell and DB identity."""
    import shlex
    require(len(blocks)==12 and set(targets)=={'old','pc4','new'},'move inputs')
    trusted=targets["old"]["space_pin"]
    require(re.fullmatch("[0-9a-f]{64}",trusted),"workspace approval")
    for k in ('service','pass','bundle'):
        require(len({str(v[k]) for v in targets.values()})==3,'target isolation')
    def fill(s,value):
        body,n=re.subn(r"'<[^'\n]+>'",lambda _:shlex.quote(str(value)),s)
        require(n==1,'blank')
        return body
    def command(role,index,mark,proof=False,arg=None,manifest='',target=''):
        settings=targets[role]
        require(settings.get("space_pin")==trusted and str(settings.get("space_record","")).startswith("/"),"workspace approval")
        for name in ("service","pass","bundle"):
            require(len({str(t[name]) for t in targets.values()})==3,"move targets changed")
        prep=re.sub(r"(?m)^(\w+)='<[^'\n]+>'$",lambda m:m[1]+'='+shlex.quote(str(settings[m[1]])),blocks[0])
        body=blocks[index] if arg is None else fill(blocks[index],arg)
        require("'<" not in prep+body and all(re.fullmatch(r'(?:[a-f0-9]{64})?',v) for v in [target,manifest]),'move values')
        rc,text=perform(role,prep+'\nmanifest='+manifest+'\ntarget='+target+'\n'+body)
        require(rc==0 and 'MOVE_STOP' not in text,'move step '+str(index))
        matches=re.findall('(?m)^'+re.escape(mark)+(r' ([a-f0-9]{64})' if proof else '')+'$',text)
        require(len(matches)==1,'move marker '+mark)
        return matches[0]
    def advance(*args):
        # Callbacks must raise on failure. An omitted or non-True result also stops the sequence.
        require(transition(*args) is True,"transition failed "+args[0])
    old=observe('old',online=True)
    require(re.fullmatch("[0-9a-f]{64}",old),"source identity")
    command('old',1,'SOURCE_68_OK')
    advance('stop-writers')
    require(observe('old')==old,'source replaced')
    pin=command('old',2,'BACKUP_68',True)
    advance('copy-to-pc4',pin)
    seen={old}
    for role in ('pc4','new'):
        if role=='new':
            advance('stop-old-db')
            advance('start-data-only')
        dest=command(role,3,'EMPTY_TARGET',True,pin)
        require(dest not in seen and dest==observe(role),'wrong target')
        seen.add(dest)
        command(role,4,'RESTORED_68',True,dest,pin)
        require(observe(role)==dest,'restored target changed')
    check=command('new',5,'CHECK_68',True,manifest=pin,target=dest)
    command('new',6,'FORWARD_72_OK',arg=check,manifest=pin,target=dest)
    command('new',7,'ORIGINAL_ROWS_OK 0074_device_withdrawal',manifest=pin,target=dest)
    require(observe('new')==dest,'base target changed')
    return dest

def observe_db(connection,move68,*,online=False):
    # Same product fingerprint as EMPTY_TARGET. Do not reuse a previous shell answer.
    with connection() as c:
        return move68.identity(c,online=online)

def fields214(inputs,stage,every,since):
    old,moved=inputs
    require(re.fullmatch(r"[1-9][0-9]{0,15}",old) and re.fullmatch(r"(0|[1-9][0-9]{0,4})[.][0-9]{2}",moved),"capacity readings")
    return dict(STAGE=stage,EVERY=str(every),SINCE=since,OLD_DAILY=old,MOVED=moved)

def stats_round(original,trial,run,identity,prepare,container,every,module_pin,inputs):
    from preparation import render
    import shlex
    require(re.fullmatch('[A-Za-z0-9_.-]+',container) and re.fullmatch('[1-9][0-9]?',str(every)),'WAL inputs')
    baseline=identity()
    def call(n,body):
        fields={"CONTAINER":container} if n=="213" else fields214(inputs,"S1",every,"none")
        script=render(body,**fields)
        require("'<" not in script,"WAL input")
        result=run(script,'')
        require(identity()==baseline,"WAL origin changed")
        return result
    validate_shutdown(*call('213',original['213']),'213',baseline,identity())
    rc,out=call('213',trial['213'])
    require(rc==0 and len(re.findall(r"(?m)^WAL_STATS_OK 하루 평균 \d+\.\d\dGiB$",out))==1 and 'WAL_STATS_SHORT' not in out,'trial statistics')
    require(prepare() is True,"WAL preparation") # 90a, 90b and 91 in sequence.
    validate_shutdown(*call('214',original['214']),'214',baseline,identity())
    return provisional(trial['214'],run,baseline,identity,every,module_pin,inputs)
def provisional(body,run,baseline,identity,every,module_pin,inputs,confirm=None,opening=False):
    import shlex
    require(re.fullmatch("[1-9][0-9]?",str(every)) and (confirm is None or re.fullmatch(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ",confirm)),"capacity inputs")
    from preparation import render
    require(not opening or confirm,"open since")
    fields=fields214(inputs,"open" if opening else "S1" if confirm is None else "confirm",every,confirm or "none")
    require(identity()==baseline,"WAL statistics changed")
    script=render(body,**fields)
    rc,text=run(script,'')
    lines=text.splitlines()
    require(rc==0 and identity()==baseline and not re.search(r'중단|Traceback|오류|거절|FAILED|STOP|Error|enough[ =]+false|WAL_STATS_',text,re.I),'capacity refused')
    phase="S1 상태 (?:off|on-after-restart)" if confirm is None else "open 상태 on" if opening else "confirm 상태 on"
    rows=[s for s in lines if "단계 " in s]
    require(len(rows)==1 and re.fullmatch(r"단계 "+phase+r" 통계 \d+\.\d시간 DB 디스크 \d+\.\d\dGiB WAL 디스크 \d+\.\d\dGiB 보관 실패 0건 WAL 디스크가 DB 디스크와 (?:같음|다름)",rows[0]) and text.count("보관 실패")==1,"trial archive state")
    require(re.fullmatch("[a-f0-9]{64}",module_pin) and [s for s in lines if "TRIAL_MODULE" in s]==["TRIAL_MODULE /var/lib/continuous-trial/tools/pitr_archive.py "+module_pin],"WAL module origin")
    marks=[s for s in lines if re.search("CAPACITY_|NULL_REASON|enough",s,re.I)]
    if opening:
        require(marks==["NULL_REASON 기준 백업이 아직 없음. 이것 하나뿐임","CAPACITY_STILL_OK open"],"open evidence")
        return True
    if confirm is not None:
        stamp(confirm)
        require(marks==["CAPACITY_CONFIRMED enough=true"],"capacity unconfirmed")
        return True
    require(len(marks)==2 and marks[0]=="NULL_REASON 기준 백업이 아직 없음. 이것 하나뿐임","provisional evidence")
    m=re.fullmatch(r"CAPACITY_PROVISIONAL_OK SINCE=(20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ) 마지막 (20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ)",marks[1])
    require(m and stamp(m[2])-stamp(m[1])==timedelta(days=int(every)),"provisional deadline")
    return m[1]
