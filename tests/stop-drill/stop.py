"""Five offline desks. No product imports, subprocess, clipboard, key material or network."""
import base64, csv, hashlib, json, os, secrets, sys, time
from pathlib import Path
HERE=Path(__file__).resolve().parent
PINS={'practice.py':'61b50fcd9b824edde9a77a9d841d0eaab43a9d4f4fa085ba4a88fd24cfb2158e',
      'seats.py':'8b2ffc97c7938a530c8c0befa1945fd1687ccad121a71789b2de73784e283e13',
      'order.json':'d181c73e027e093b05896f36abf5ac6001594d133c566364120d945bdc1e0712'}
def digest(s):return hashlib.sha256(s).hexdigest()
def load(name):
    data=(HERE/name).read_bytes()
    if digest(data)!=PINS[name]:raise SystemExit('【연습】파일 불일치 · 모두 중단')
    return data
for f in PINS:load(f)
sys.path.insert(0,str(HERE))
from seats import read,say,need,Stop,fmt,UNIT
from practice import score
PLAN=json.loads(load('order.json'))
ROUTE=PLAN[:9]+[dict(seq=40+i,pc=i,id='본체 점검') for i in (1,2,4,5,3)]+PLAN[9:]
# Integer milliseconds. Actual tool observations plus the high budgets for 12 unmeasured rows.
MS={1:1787,2:0,3:13300,4:0,5:0,6:658,7:0,8:860,9:930,
    10:1135,11:286,12:313,13:1738,14:312,15:315,16:1625,17:567,18:838,19:978,20:557,
    24:669,25:786,26:992,27:576,37:315}
RESULT=('capture OK|SVSTOP1|SVSIG1 세 줄|T0 준비|T1 네 값|STOP_RECHECK_OK · 처음 PIN과 원래 만료|'
        'STOP_SIGNATURE_PLACED|STOP_EVIDENCE_READY|GO · 원래 기한 유지|prepared|prepared|prepared 공식|'
        'switched|switched 공식|NODE_BUNDLES_READY|CARRIED 5|NODE_CREATED node1|NODE_CREATED node2|'
        'NODE_CREATED node3|NODE_CREATED node4|RELAY_READY|NODE_CREATED node5|공개키 지문 일치|'
        'RECORD_READY node1|RECORD_READY node2|RECORD_READY node3|RECORD_READY node4|RECORD_READY node5|'
        'NODE5_FW_SHOWN · 다른 허용 없음|NODE5_FW_CHECKED|verified running 다섯 · FIVE_NODES_STARTED · NODE_GRANT_UNTIL|'
        'NODE5_FW_CHECKED|NODE5_CONNECTED|NODE5_TIMEOUT|NODE5_CONNECTED|S12 CLOSED · 작업 일치|공식 complete').split('|')
WINDOWS={16:'운반 일반',29:'표시와 추가 관리자 역할',31:'기동 일반',32:'규칙 확인 관리자 역할',36:'마감 일반'}
def code(seed):return str(int(digest(('drill/'+seed).encode())[:12],16)%1000000).zfill(6)
def message(seed,response=False):
    # Non-product markers. Same line widths as the observed 11-line example and three-line reply.
    raw=hashlib.shake_256(('DEMO/'+seed+('/reply' if response else '/request')).encode()).digest(64 if response else 456)
    data=base64.b64encode(raw).decode('ascii')
    prefix='DEMOS1' if response else 'DEMOST1'
    return [f'{prefix} {len(data)} {digest(data.encode())}']+[data[i:i+64] for i in range(0,len(data),64)]
def normal():
    if os.name!='nt':return os.geteuid()!=0
    import ctypes as c
    from ctypes import wintypes as w
    token=w.HANDLE()
    api=c.WinDLL('advapi32')
    need(api.OpenProcessToken(w.HANDLE(-1),8,c.byref(token)),'권한 확인 실패')
    try:
        flag=w.DWORD();size=w.DWORD()
        need(api.GetTokenInformation(token,20,c.byref(flag),4,c.byref(size)) and size.value==4,'권한 확인 실패')
        return flag.value==0
    finally:c.WinDLL('kernel32').CloseHandle(token)

class Log:
    def __init__(self,pc):
        self.file=HERE/('drill-PC%d-%s.csv'%(pc,secrets.token_hex(6)))
        self.out=self.file.open('x',encoding='utf-8-sig',newline='')
        self.writer=csv.writer(self.out)
        self.writer.writerow(['연습','회','PC','항목','초','연속'])
        self.pc=pc
        say('시간 기록 '+self.file.name)
    def __call__(self,turn,label,ns,count=''):
        self.writer.writerow(['연습',turn,self.pc,label,fmt(ns),count])
        self.out.flush()

class Desk:
    def __init__(self,pc,session,record,ask=read,show=say,clock=time.monotonic_ns,wall=time.time_ns,sleep=time.sleep):
        self.pc,self.session,self.record=pc,session,record
        self.ask,self.show,self.clock,self.wall,self.sleep=ask,show,clock,wall,sleep
        self.t0=self.w0=None
        self.turn=1
        self.streak=0
    def elapsed(self):
        a=self.clock()-self.t0
        b=self.wall()-self.w0
        need(a>=0 and b>=0 and abs(a-b)<UNIT,'시계가 바뀌었습니다')
        return max(a,b)
    def guard(self):
        t=self.elapsed()
        need(t<3600*UNIT,'한 시간 만료')
        if self.pc==3 and self.n in (1,2,4,5,6,7,8,9,43,10) and not self.begun:
            need(t<=900*UNIT,'GO 마지막 시각 지남')
        return t
    def answer(self,prompt,want='',hidden=False):
        got=self.ask(prompt,hidden)
        self.guard()
        need(got==want,'입력 불일치')
    def pause(self,ms):
        if ms:self.sleep(ms/1000)
        self.guard()
    def val(self,name):
        n=self.n
        tag={'WANT':'evidence','PIN':'paper' if n==23 else 'evidence',
             'Pin':'firewall','TAR_SHA':'tar'+str(self.pc),'TARSHA':'tar5',
             'LIMITS_SHA':'limits'+str(self.pc),'LIMITSSHA':'limits5',
             'CHECK':'check'+str(self.pc)}.get(name,name)
        h=digest((self.seed+'/'+tag).encode())
        return {'DST':'192.0.2.5','PORT':'54321','SRC':'192.0.2.'+str(self.pc),
                'EPOCH':'DEMO-02','TENANT':'DEMO-01','OPERATION':'DEMO-'+h[:8],
                'EVIDENCE':'DEMO-STOP-'+h[:12],'SIG':'DEMO-SIG-'+h[:12],
                'PYTHON':'DEMO-PY','REPO':'DEMO-REPO'}.get(name,h)
    def step(self,r):
        n=self.n
        if n>40:
            self.answer('이 본체 전원·절전·업데이트 표시를 직접 보고 설정 변경 없이 YES','YES')
            return
        if n in WINDOWS:
            challenge=secrets.token_hex(3)
            self.show(WINDOWS[n]+' · 새 일반 창만 열고 안내의 window 실행 · 번호 '+challenge)
            self.answer('새 연습 창을 닫고 거기서 본 여섯 자리',code('window/'+challenge))
        if n in (3,31):
            self.answer('다른 접속 없음과 가상 관리자 창 종료를 확인 · 실제 K1은 실행 금지 · Enter')
            self.pause(7978)
            self.answer('모의 NONE · AGENTS STOPPED · 종료 0이면 YES','YES')
        if n==2:self.show('가상 PC3 내용 · PC5의 모의 PC3 창에서도 같은 열한 줄을 봅니다. PIN만 직접 적어 가세요.')
        if n==1:self.show('처음 적을 모의 PIN '+self.val('PIN')+' · 증거 60분 · GO 15분')
        if n in (6,7,8):self.show('원래 PIN과 만료를 대조 · 모의 PIN '+self.val('PIN'))
        if n==4:self.answer('서명 세 줄을 확인 · 같은 사용자로 가상 재접속 한 번 Enter')
        if n==16:self.answer('258b 역할 종료 · 149 완료 · 운반 준비 Enter')
        if n==36:self.answer('PC3 두 번째 성공과 관리자 역할 종료 확인 Enter')
        if r['barrier']:self.answer('앞 단계·본체·창 전환 결과가 모두 맞으면 Enter')
        if n in (3,34):self.answer('수동 붙임 대역 · DEMO-PASTE만 입력','DEMO-PASTE')
        if n==7:self.answer('378의 처음 PIN과 원래 만료, 종료 0이면 YES','YES')
        if n==10:self.answer('다섯 본체 점검 완료 · 원문 60분·증거 45분 이상 · 옛 등록 퇴역 확인 YES','YES')
        if n==13:self.answer('등록 전환 뒤 앞으로만 진행 · YES','YES')
        if n==35:self.answer('PC2의 NODE5_TIMEOUT과 종료 1을 모두 본 경우만 YES','YES')
        for field in r['direct']:
            val=self.val(field)
            if field in ('SIG','EVIDENCE'):
                lines=message(self.seed,field=='SIG')
                if field=='EVIDENCE':
                    self.show('PC5에서 보는 가상 PC3 원본 · 아래 열한 줄만 한 번에 선택해 복사하세요. 제목은 제외합니다.\n'+'\n'.join(lines))
                else:
                    self.show('PC5에서 적어 온 연습 응답 세 줄을 순서대로 입력하세요. PC3는 답을 표시하지 않습니다.')
                for j,part in enumerate(lines,1):
                    self.answer(f'{field} 연습 {j}/{len(lines)}',part)
                challenge=secrets.token_hex(3)
                self.answer('모의 전달 끝 확인 '+challenge,challenge)
                continue
            if field=='WANT':
                self.answer('PC3에서 직접 적어 온 연습 PIN 64자',val)
                continue
            self.show('가상 원본 '+field+' · '+val)
            self.answer(field+' 연습값만 복사',val)
        if r['word']:self.answer('직접 결정 '+r['word'],r['word'])
        if n not in (3,34):self.answer('대상과 준비 확인 · 시작 Enter')
        if n==10:
            self.guard()
            self.begun=True
        if n==30:self.answer('가상 PC3만 허용 · ADD','ADD')
        if n in (3,31):
            if n==31:self.answer('node1~5 다섯 대 기동 · START FIVE','START FIVE')
            self.answer('연습 문구 DEMO-ONLY!7x만 입력','DEMO-ONLY!7x',True)
        self.pause(MS.get(n,5000)+(5000 if n==34 else 0))
        if n==9:self.show('가상 원문 75분·증거 60분으로 출발 · BEGIN까지 남은 초 '+str((900*UNIT-self.guard())//UNIT))
        if n==3:
            self.show('가상 세 줄 · PC3에서 확인할 때까지 유지')
            self.show('세 줄을 적어서 PC3로 가져가세요.\n'+'\n'.join(message(self.seed,True)))
        if n==2:self.show('모의 전달 원문\n'+'\n'.join(message(self.seed)))
        self.answer(RESULT[n-1]+(' · 종료 1' if n==34 else ' · 종료 0')+' · 맞으면 YES','YES')
    def run(self):
        self.seed=self.session+'/'+str(self.turn)
        self.begun=False
        self.t0=self.w0=None
        prior=0
        for i,r in enumerate(ROUTE):
            if r['pc']!=self.pc:continue
            self.n=r['seq']
            self.show(f'{self.turn}/3회 · PC{self.pc} · '+(str(self.n) if self.n<40 else '9 뒤')+' '+r['id']+' · '+r.get('role','본체')+' 역할만')
            if i==0:
                need(self.ask('가상 정지·시계 일치·다섯 대 준비 확인 · 136b 계측 시작 Enter',False)=='','준비 중단')
            elif ROUTE[i-1]['pc']!=self.pc:
                src=ROUTE[i-1]['pc']
                need(self.ask(f'PC{src}에서 받은 여섯 자리',False)==code(self.seed+'/'+str(i)),'차례 또는 번호 불일치')
            if self.t0 is None:self.t0=self.clock();self.w0=self.wall()
            before=self.guard()
            if before>prior and i and ROUTE[i-1]['pc']!=self.pc:
                self.record(self.turn,'다른 본체 작업·왕복 포함 대기',before-prior)
            if self.n<40:
                labels=[k for k in r['fields'] if k not in r['direct']]
                if labels:self.show('모의 준비 카드 · '+', '.join(labels))
            self.step(r)
            end=self.guard()
            delta=end-before
            self.record(self.turn,str(self.n)+' '+r['id'],delta)
            self.show('단계 '+fmt(delta)+'초')
            prior=end
            if i+1<len(ROUTE) and ROUTE[i+1]['pc']!=self.pc:
                self.show('다음 PC'+str(ROUTE[i+1]['pc'])+'에 적을 번호 '+code(self.seed+'/'+str(i+1)))
        if self.pc==3:
            self.streak=score('4',end/UNIT,self.streak)
            self.record(self.turn,'걷기·처리 포함 전체',end,self.streak)
            self.show(f'전체 {fmt(end)}초 · 연속 {self.streak}/3')
            need(self.streak>0,'2880초 이상')
        self.turn+=1
    def series(self):
        try:
            for _ in range(3):self.run()
        except (Stop,EOFError,KeyboardInterrupt,OSError):
            self.streak=0
            self.record(self.turn,'중단',max(0,self.clock()-self.t0) if self.t0 is not None else 0,0)
            raise
        self.show('시간 기준 세 번 연속 충족 · 처리 대역 예행 전용 · 현장 보류' if self.pc==3 else '이 본체 완료 · PC3에서 전체 판정 확인')

def main(args):
    say('정지 증거 연습 · 실제 키·망·관리자 사용 금지 · 6·7장 보류')
    out=None
    try:
        need(sys.stdin.isatty() and sys.stdout.isatty() and normal(),'직접 연 일반 창에서만 진행')
        if args==['window']:
            x=read('연습 창의 영문 소문자·숫자 여섯 글자')
            need(len(x)==6 and all(c in '0123456789abcdef' for c in x),'번호')
            say('이 일반 창을 닫고 원래 연습 창에 입력 · '+code('window/'+x))
            return 0
        need(not args,'인자 오류')
        val=read('이 본체 번호 1~5')
        need(val in ('1','2','3','4','5'),'본체 번호')
        pc=int(val)
        need((os.name=='nt' and pc==5) or (sys.platform=='linux' and pc<5),'본체 운영체제')
        session=str(10000000+secrets.randbelow(90000000)) if pc==3 else read('PC3의 여덟 자리 연습 번호')
        need(len(session)==8 and session.isascii() and session.isdecimal(),'번호 오류')
        say('연습 번호 '+session+' · 실제 자리에서 한 분만 진행')
        out=Log(pc)
        Desk(pc,session,out).series()
        return 0
    except (Stop,EOFError,KeyboardInterrupt,OSError) as exc:
        say('전체 중단 · '+(str(exc) if isinstance(exc,Stop) else '입력 또는 기록 오류')+' · 연속 0/3 · 나머지 창도 종료')
        return 1
    finally:
        if out:out.out.close()
if __name__=='__main__':raise SystemExit(main(sys.argv[1:]))
