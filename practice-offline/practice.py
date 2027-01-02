"""PC5 offline exercise. No paths, processes, network or stored scores."""
import hashlib, hmac, secrets, time

names = {'1':'일반 → 승인 로그인','2':'부팅 등록','3':'첫 갱신 마감 (모의)','4':'정지 증거 → 창설 마감'}
class Stop(Exception): pass

def score(mode, elapsed, prior):
    return prior+1 if (elapsed < 2880 if mode=='4' else elapsed <= 240) else 0

def drill(mode, node, read=input, show=print, clock=time.perf_counter, wall=time.time, walks=None):
    if mode not in ('1','4'): raise Stop('종류')
    key=secrets.token_bytes(32)
    def value():
        return secrets.token_hex(32)
    batch, request, container, grant = (value() for _ in range(4))
    slot='node'+node
    limit=3600 if mode=='4' else 300
    def start():
        return clock(),wall()
    extra=0
    def elapsed(t):
        return max(clock()-t[0],wall()-t[1])+extra
    t=None
    def ask(label, want=''):
        show((f'[{elapsed(t):.1f}초] ' if t else '[준비] ')+label)
        got=read('연습 · 실제 암호 입력 금지 > ')
        if t and elapsed(t)>=limit: raise Stop('기한 지남')
        if got!=want: raise Stop('불일치 또는 중단')
    def compare(label,x):
        show('가상 원본',label,'\n'+x)
        ask('원본과 대조해 연습 값만 복사해 넣으세요',x)
    def ok(msg):
        ask(msg+' · 모두 보이면 YES','YES')
    def step(pc,action,result):
        ask(f'PC{pc} · {action} · 시작 Enter')
        ok('연습 결과 '+result)
    def walk(route):
        nonlocal extra
        if walks is None:
            ask(route+' · 같은 거리만큼 걸어 돌아오세요. 다른 기기에는 손대지 않고 도착 뒤 Enter')
        else:
            seconds=walks[route]
            extra+=seconds
            show(route,'실측 편도 가산',str(seconds),'초')
    def sign(payload,word):
        ask('가상 K1 · 다른 창 없음 · 직접 '+word,word)
        ask('실제 암호 금지 · 연습 문구 DEMO-ONLY','DEMO-ONLY')
        sig=hmac.digest(key,payload.encode(),'sha256').hex()
        show('가상 서명 응답',sig)
        supplied=read('위의 가상 서명 64자를 복사해 넣으세요 > ')
        if not hmac.compare_digest(supplied.encode(),hmac.digest(key,payload.encode(),'sha256').hex().encode()):
            raise Stop('연습 응답 오류')
    show('연습 전용 · 실제 암호, 실제 코드, 실제 자료를 절대 입력하지 마세요.')
    if mode=='1':
        show('시간 밖 · 157, 관리자 설정과 166, K1, 화면 열기까지 끝난 가정')
        ask('가상 PC5 일반 로그인 연습 계정 DEMO','DEMO')
        ask('가상 승인 로그인 확인을 시작하려면 Enter')
        t=start()
        ask('가상 승인 계정 DEMO','DEMO')
        ask('가상 로그인 문구 DEMO-ONLY','DEMO-ONLY')
        digits=str(100000+secrets.randbelow(900000))
        ask('가상 전화에 표시된 연습 번호 '+digits,digits)
        ok('같은 사용자 · 두 방법 확인 · 실측 완료')
    else:
        ask('모의 세 서버 정지 · 원문 75분 이상 · 새 OUT · 136b 시작 Enter')
        t=start()
        ok('PC3 capture OK · 종료 코드 0')
        ask('258a · 연습 자료 내보내기 Enter')
        compare('PC3 258a · SVSTOP1 연습 자료',request)
        walk('PC3 → PC5')
        compare('258b 원본 지문',request)
        sign(request,'SIGN')
        ok('258b 응답 세 줄 (모의)')
        walk('PC5 → PC3')
        step(3,'T0·T1 뒤 378','STOP_RECHECK_OK · 처음 PIN·원래 만료·종료 0')
        step(3,'258c','응답 설치')
        step(3,'136d','증거 확인')
        step(3,'263a begin','GO · 증거 45분 이상 가정')
        walk('PC3 → PC1 → PC2 → PC4 → PC5 → PC3 · 전원·절전·업데이트 육안 확인 동선')
        ask('옛 등록 퇴역 · 원문 60분 이상, 마지막 시각 안이면 BEGIN','BEGIN')
        if elapsed(t)>900: raise Stop('begin 전 여유 부족 · 263a 재판정')
        step(3,'status','prepared')
        step(3,'공식 조회','prepared')
        ask('앞으로만 진행 · 대상 대조 후 ENROLL','ENROLL')
        step(3,'공식 조회','switched')
        step(3,'149','설정 생성')
        step(5,'carry','CARRIED')
        pins=[value() for _ in range(5)]
        for i in range(1,6):
            if i in (2,3): walk('PC5 → PC2' if i==2 else 'PC2 → PC5')
            compare(f'PC3의 PC{i} 설정 해시',pins[i-1])
            step(i,'150' if i<5 else '151b','설정 배치 · 노드 꺼짐')
        step(5,'151c','PC5 설정')
        compare('171 종이 공개키 지문',grant)
        for i in range(1,6):
            if i in (2,3): walk('PC5 → PC2' if i==2 else 'PC2 → PC5')
            compare('1장 기록 PC'+str(i),value())
            step(i,'215a' if i<5 else '215b','RECORD_READY')
        step(5,'371 show','NODE5_FW_SHOWN')
        ask('PC3만 허용 · 모의 ADD','ADD')
        ok('NODE5_FW_CHECKED · 관리자 창 종료 · 원격 창 닫기')
        sign('node1 node2 node3 node4 node5'+batch,'START FIVE')
        ok('running 다섯 · NODE_GRANT_UNTIL 기록')
        step(5,'371 check','NODE5_FW_CHECKED')
        step(3,'372','NODE5_CONNECTED')
        walk('PC5 → PC2')
        ask('PC2 예상 거절 확인을 시작하려면 Enter')
        time.sleep(5)
        ok('PC2 372 NODE5_TIMEOUT · 종료 1')
        walk('PC2 → PC5')
        step(3,'372','NODE5_CONNECTED')
        step(5,'168','CLOSED')
        step(3,'공식 조회','complete')
    used=elapsed(t)
    if used>=limit: raise Stop('기한 지남')
    return used

def main():
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from seats import Round, Sheet, series, read, say, need, Stop as Halt
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        say('직접 연 터미널에서만 실행하세요.')
        return 1
    try:
        say('실제 키·계정·인증번호 사용 금지 · 현장 시작 보류')
        if sys.argv[1:]==['linux']:
            pc=read('이 본체 번호 1~4')
            need(pc in ('1','2','3','4'),'PC 번호')
            while True:
                code=read('PC5의 새 회차 번호 17자리 · 끝내려면 Enter')
                if not code: return 0
                Round(code).linux(pc)
        need(not sys.argv[1:],'실행 인자')
        mode=read('1 승인 로그인  2 부팅  3 첫 마감  4 정지 증거')
        need(mode in names,'번호')
        if mode in ('1','4'):
            for count in range(3):
                used=drill(mode,'1',show=lambda *items:say(' '.join(items)))
                say(f'{names[mode]} {used!r}초')
                need(score(mode,used,count)>0,'시간 초과')
                say(f'연속 {count+1}/3 · 현장 사용 보류')
            return 0
        node=read('대상 PC 번호 · 부팅 1~4, 첫 마감 1~5')
        need(node in tuple('1234' if mode=='2' else '12345'),'대상')
        budget=read('처리 가정 1 짧게 또는 2 길게')
        need(budget in ('1','2'),'처리 가정')
        lead=read('발행 전 각 창 준비 시간 60, 120, 300초')
        need(lead in ('60','120','300'),'준비 시간')
        size=read('연습 문구 글자 수 8~64 · 실제 암호 정보 입력 금지 · 기본 12는 Enter') or '12'
        need(size.isascii() and size.isdecimal() and len(size)<=2 and 8<=int(size)<=64,'글자 수')
        say('W 직접 걸음 · 발행은 부팅 PC3, 첫 마감 PC4 · 같은 PC가 대상이면 창 하나')
        need(read('모든 창 시각 일치와 준비 확인 · 각 화면을 크게 한 뒤 Enter')=='','준비 중단')
        series(mode,node,budget,int(lead),int(size),record=Sheet(mode,node,budget))
        return 0
    except (Halt,Stop) as exc:
        say('중단 · '+str(exc)+' · 연속 0/3 · 원인을 고친 뒤 새 표로 시작하세요.')
        return 1
    except (EOFError,KeyboardInterrupt,OSError):
        say('중단 · 연속 0/3 · 다른 창도 중단하세요.')
        return 1

if __name__=='__main__':
    raise SystemExit(main())
