"""Offline rehearsal. Only synthetic values. No device discovery or remote control."""
import csv
import getpass
import hashlib
import re
import secrets
import time
from datetime import datetime, timezone

WARN = '【연습 · 실제 암호 입력 금지】'
UNIT = 1_000_000_000

class Sheet:
    """Save durations only. Inputs, codes and fingerprints never enter this file."""
    def __init__(self, mode, node, budget):
        self.name='practice-'+secrets.token_hex(5)+'.csv'
        self.fixed=['부팅' if mode=='2' else '첫 마감','PC'+node,'W',budget]
        with open(self.name,'x',encoding='utf-8-sig',newline='') as f:
            csv.writer(f).writerow(['연습','대상','이동','처리 가정','회','단계','초','연속'])
        say('이 창을 연 폴더에 시간만 기록합니다 · '+self.name)

    def __call__(self,number,label,ns,streak):
        with open(self.name,'a',encoding='utf-8',newline='') as f:
            csv.writer(f).writerow(self.fixed+[number,label,fmt(ns) if ns is not None else '',streak])

class Stop(Exception):
    pass

def need(condition, why):
    if not condition:
        raise Stop(why)

def fmt(ns):
    return f'{ns//UNIT}.{ns%UNIT:09d}'.rstrip('0').rstrip('.')

def rows(sha):
    return '\n'.join(f'{i+1}  {sha[8*i:8*i+8]}' for i in range(8))

def say(msg):
    print(WARN, msg, flush=True)

def read(msg, hidden=False):
    prompt = WARN+' '+msg+' > '
    return getpass.getpass(prompt) if hidden else input(prompt)

def new_code(mode, node, budget, lead, wall=time.time_ns):
    return f'{mode}{node}{budget}{wall()//UNIT+lead:010d}{secrets.randbelow(10000):04d}'

class Round:
    def __init__(self, code, ask=read, show=say, now=time.monotonic_ns,
                 wall=time.time_ns, sleep=time.sleep):
        need(re.fullmatch(r'(2[1-4]|3[1-5])[12][0-9]{14}',code),'회차 번호 오류')
        self.code=code
        self.boot=code[0]=='2'
        self.node=code[1]
        self.source='3' if self.boot else '4'
        self.slot='node'+self.node
        self.budget=code[2]
        self.ask,self.show,self.now,self.wall,self.sleep=ask,show,now,wall,sleep
        self.start=int(code[3:13])*UNIT
        self.initial=wall()
        self.origin=now()
        self.delay=self.start-self.initial
        need(0<self.delay<=600*UNIT,'시작 시각이 지났거나 시계 차이')
        self.raw=('OFFLINE-'+code).encode()
        self.ref=hashlib.sha256(self.raw).hexdigest()
        self.marks={}
        self.events=[]
        self.limit=min(300*UNIT,900*UNIT-self.delay) if self.boot else 300*UNIT

    def elapsed(self):
        mono=self.now()-self.origin
        real=self.wall()-self.initial
        need(mono>=0 and abs(real-mono)<UNIT,'시계 변경')
        return max(mono,real)-self.delay

    def mark(self,label,margin=0):
        used=self.elapsed()
        need(0<=used<self.limit,'5분 기한 초과')
        need(self.limit-used>=margin*UNIT,'서명 여유 부족')
        prior=self.events[-1][1] if self.events else 0
        need(used>=prior,'시간 역전')
        self.events.append((label,used))
        self.marks[label]=used
        self.show(f'{label} · 단계 {fmt(used-prior)}초 · 누적 {fmt(used)}초')
        return used

    def start_at(self,role):
        when=datetime.fromtimestamp(self.start//UNIT,timezone.utc)
        self.show(f'{self.code} · {role} · {self.slot} · {when:%H:%M:%S} UTC에 자동 발행')
        remaining=-self.elapsed()
        need(remaining>0,'준비 지연')
        self.sleep(remaining/UNIT)
        need(0<=self.elapsed()<UNIT,'시작 지연 또는 시계 변경')
        self.show(('10b 부팅' if self.boot else '142a 첫 마감')+' · 시작 · 5분')

    def step(self,label,prompt,expected='',margin=0,hidden=False):
        self.mark(label+' 전',margin)
        if margin:
            self.show(f'서명까지 남은 기한 {(self.limit-self.elapsed())//UNIT}초 · {margin}초 미만이면 중단')
        got=self.ask(prompt,hidden)
        need(got==expected,label+' 오입력')
        self.mark(label,margin)

    def process(self,label,short=False):
        self.show(label+' 처리 중 · 가정값')
        self.sleep((1 if short else 2) if self.budget=='1' else (5 if short else 15))
        self.mark(label)

    def ticket(self,tag,*values):
        body=','.join(str((n+999999)//1000000) for n in values)
        return body+'-'+hashlib.sha256((self.code+tag+body).encode()).hexdigest()[:6]

    def take(self,tag,count):
        text=self.ask(tag+' 결과 번호 · 측정 밖',False)
        need(re.fullmatch('[0-9]{1,6}(,[0-9]{1,6})*-[0-9a-f]{6}',text) and len(text)<=25,'결과 형식')
        nums=[int(v)*1000000 for v in text.split('-')[0].split(',')]
        need(len(nums)==count and text==self.ticket(tag,*nums),'다른 회차 또는 결과 오타')
        return nums

    def linux(self,pc):
        need(pc in {self.source,self.node} and pc!='5','다른 PC')
        self.start_at('PC'+pc)
        if pc==self.source:
            self.show('발행 원본 · 공개 연습 지문만 촬영 가능\n'+rows(self.ref))
            if not self.boot:
                self.step('PC4 복귀','PC5 서명 종료 뒤에만 PC4로 돌아와 결과 열기 Enter')
                self.show('연습 결과 · '+self.slot+'/permit.json · '+self.slot+'/permit.sig · 종료 코드 0')
                self.step('PC4 확인','두 경로 및 종료 0 확인 Enter')
                self.show('PC4 결과 번호 · 나중에 옮기세요 '+self.ticket('PC4',self.marks['PC4 복귀'],self.marks['PC4 확인']))
        if pc==self.node:
            self.step('GO','PC5 완료 줄을 본 뒤에만 GO '+self.slot,'GO '+self.slot)
            self.process('10c' if self.boot else '142c')
            self.step('대상 결과','BOOT_REGISTERED · 종료 0 확인 Enter' if self.boot else '마감 증명 · 종료 0 확인 Enter')
            self.show('대상 결과 번호 '+self.ticket('대상',self.marks['GO'],self.marks['대상 결과']))
        self.show('이 화면을 유지하세요. 결과 번호 입력은 PC5에서 측정 뒤에 합니다.')

    def pc5(self,length):
        need(8<=length<=64,'연습 문구 길이')
        phrase=('DEMO-ONLY!7x'*6)[:length]
        self.start_at('PC5')
        self.step('PC5 도착','발행 화면 확인 후 PC5에 도착하면 Enter')
        if self.boot:
            self.step('운반 종료','노드5 꺼짐 · 10a 요청과 10b 폴더 일치 · 운반과 SSH 자식 모두 종료 확인 Enter')
        self.process('261 및 K1')
        margin=60 if self.boot else 120
        self.step('K1 확인','PC5_OTHERS_NONE · AGENTS STOPPED · 종료 0 확인 Enter',margin=margin)
        if self.boot:
            self.process('원문 검사',True)
            self.show(self.slot+' · TEST 세대 7 · 여덟 줄 모두 발행 화면과 비교\n'+rows(self.ref))
            self.step('눈 대조','여덟 줄이 모두 같을 때만 Enter')
            self.step('앞뒤 16자','원본 1번과 8번을 이어서 입력',self.ref[:8]+self.ref[-8:])
        else:
            # Do not show the correct answer on a failed attempt or retry signing.
            for attempt in range(2):
                entered=self.ask('PC4 원본 64자 · 여덟 묶음을 공백 없이 한 줄로 입력',False)
                self.mark('전체 입력 '+str(attempt+1))
                if entered==hashlib.sha256(self.raw).hexdigest():
                    break
                need(attempt==0 and self.ask('서명 호출 전 단순 오타만 1회 정정 · 오타면 TYPO, 불일치면 중단',False)=='TYPO','원문 불일치')
                self.mark('오타 정정')
            self.process('원문 검사',True)
            self.show(self.slot+' · TEST 세대 7 · 여덟 줄 모두 발행 화면과 비교\n'+rows(self.ref))
            self.step('눈 대조','여덟 줄이 모두 같을 때만 Enter')
        need(hashlib.sha256(self.raw).hexdigest()==self.ref,'원문 변경')
        self.show(f'{self.slot} · 남은 {(self.limit-self.elapsed())//UNIT}초 · 대상과 기한을 확인하세요')
        if not self.boot:
            self.step('대상','대상 이름 '+self.slot,self.slot,margin)
        word='SIGN '+self.slot if self.boot else 'SIGN'
        self.step('서명',word,word,margin)
        self.step('연습 문구','연습용 문구만 입력 '+phrase,phrase,margin,True)
        self.process('서명 및 전달')
        self.step('서명 확인',('BOOT_SIGNATURE · BOOT_SIGNED' if self.boot else 'Sealed response delivered · SIGNED')+' · 종료 0 확인 Enter')
        if not self.boot:
            self.show('PC4로 가서 두 경로와 종료 0을 확인하고 PC5로 돌아오세요.')
        self.step('재개','같은 콘솔 · 같은 입력으로 174 한 번 재개 Enter')
        self.process('174 운반')
        self.step('배치',('BOOT FILES DONE · ROUND_STEP_OK' if self.boot else self.slot+' 허가를 놓음')+' 확인 Enter')
        if self.node=='5':
            self.step('173','PC5 자체 마감 173 finalize 한 번 Enter')
            self.process('173 finalize')
            self.show('연습 결과 · results/node5.json · '+hashlib.sha256(self.ref.encode()).hexdigest())
            self.step('대상 결과','결과 해시와 PC5_RENEWAL_STEP_OK finalize 확인 Enter')
            finish=self.marks['대상 결과']
        else:
            self.show('PC'+self.node+' 본체에서 GO '+self.slot+' 후 결과를 확인하세요.')
            go,finish=self.take('대상',2)
            need(self.marks['배치']<=go<finish<self.limit,'대상 순서 또는 기한 오류')
            self.events.extend([('대상 이동·GO',go),('처리와 결과 확인',finish)])
            self.show('대상 이동·GO '+fmt(go-self.marks['배치'])+'초 · 처리와 확인 '+fmt(finish-go)+'초')
        if not self.boot:
            arrival,back=self.take('PC4',2)
            need(self.marks['서명 확인']<=arrival<=back<=self.marks['재개'],'PC4 확인 순서 오류')
            self.events.extend([('PC4 복귀',arrival),('PC4 확인',back)])
            self.show('PC4 이동·확인 '+fmt(back-self.marks['서명 확인'])+'초 · 돌아와 재개 '+fmt(self.marks['재개']-back)+'초')
        need(finish<=self.elapsed()+1000000,'시계 또는 결과 오류')
        return finish

def series(mode,node,budget,lead,length,ask=read,show=say,record=None):
    scores=[]
    while len(scores)<3:
        if mode=='3':
            need(ask('142a 발행 전 · 노드5만 켜짐 · 운반과 SSH 자식 모두 종료 · 같은 콘솔 유지 확인 Enter',False)=='','발행 전 중단')
        code=new_code(mode,node,budget,lead)
        show('새 회차 '+code+' · 발행 PC와 대상 본체의 Linux 창에 같은 번호를 넣으세요.')
        trial=Round(code,ask,show)
        number=len(scores)+1
        elapsed=None
        try:
            elapsed=trial.pc5(length)
        finally:
            if record:
                prior=0
                for name,at in sorted(trial.events,key=lambda item:item[1]):
                    if not name.endswith(' 전'):
                        record(number,name,at-prior,'')
                        prior=at
                passed=elapsed is not None and elapsed<=240*UNIT
                record(number,'합계' if passed else '중단',elapsed,number if passed else 0)
        show('측정 합계 '+fmt(elapsed)+'초')
        need(elapsed<=240*UNIT,'240초 초과')
        scores.append(elapsed)
        show(f'{trial.slot} · 연속 {len(scores)}/3 · '+', '.join(map(fmt,scores))+'초')
        if len(scores)<3:
            need(ask('같은 배치와 대상으로 다음 연습 준비 Enter',False)=='','중단')
    show('연습 기준 충족 · 처리 시간은 가정값 · 현장 사용 보류')
