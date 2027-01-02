import sys,time,queue,threading,tempfile,csv,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import stop as s

class Trial(unittest.TestCase):
    def test_relay(self):
        self.assertEqual([r['seq'] for r in s.PLAN],list(range(1,38)))
        self.assertEqual(len(s.ROUTE),42)
        self.assertEqual(len(s.WINDOWS),5)
        boxes={p:queue.Queue() for p in range(1,6)}
        t=[0]
        notes={}
        sequence=[];records=[];errors=[];words=[];opens=[]
        def run(pc):
            last=['']
            def show(msg):
                last[0]=msg
                if msg.startswith('처음 적을'):notes['PIN']=msg.split()[4]
                if msg.startswith('모의 전달 원문'):notes['EVIDENCE']=msg.splitlines()[1:]
                if msg.startswith('세 줄을 적어'):notes['SIG']=msg.splitlines()[1:]
                if msg.startswith('PC5에서 보는'):self.assertEqual(msg.splitlines()[1:],notes['EVIDENCE'])
                if msg.startswith('다음 PC'):boxes[int(msg[5])].put(msg.split()[-1])
            def read(label,hidden=False):
                if '에서 받은' in label:
                    value=boxes[pc].get(timeout=3)
                    t[0]+=2*s.UNIT
                    return value
                if '새 연습 창' in label:
                    opens.append(pc)
                    return s.code('window/'+last[0].split()[-1])
                if label.startswith('PC3에서 직접'):return notes['PIN']
                if label.startswith(('SIG 연습','EVIDENCE 연습')):return notes[label.split()[0]][int(label.split()[-1].split('/')[0])-1]
                if '복사' in label:return last[0].split()[-1]
                if '끝 확인 ' in label and len(label.split()[-1])==6:return label.split()[-1]
                if 'YES' in label:return 'YES'
                if '결정' in label:
                    words.append(label.split()[-1])
                    return words[-1]
                if 'DEMO-PASTE' in label:return 'DEMO-PASTE'
                if hidden:return 'DEMO-ONLY!7x'
                if label.endswith(' ADD'):return 'ADD'
                if label.endswith(' START FIVE'):return 'START FIVE'
                return ''
            def record(turn,label,ns,streak=''):
                if label[0].isdigit():sequence.append((turn,pc,int(label.split()[0])))
                if streak!='':records.append((turn,pc,ns,streak))
            def wait(secs):t[0]+=round(secs*s.UNIT)
            try:s.Desk(pc,'12345678',record,read,show,lambda:t[0],lambda:t[0],wait).series()
            except BaseException as e:errors.append((pc,repr(e)))
        threads=[threading.Thread(target=run,args=(p,)) for p in (1,2,4,5,3)]
        for th in threads:th.start()
        for th in threads:th.join()
        self.assertFalse(errors,errors)
        self.assertEqual(sequence,[(turn,r['pc'],r['seq']) for turn in (1,2,3) for r in s.ROUTE])
        self.assertEqual(opens,[5]*15)
        self.assertEqual(words,[r['word'] for r in s.PLAN if r['word']]*3)
        switches=sum(a['pc']!=b['pc'] for a,b in zip(s.ROUTE,s.ROUTE[1:]))
        elapsed=(sum(s.MS.get(i,5000) for i in range(1,38))+2*7978+5000+2000*switches)*1000000
        self.assertEqual(records,[(j,3,elapsed,j) for j in range(1,4)])
        print('FIVE_DESKS_OK',switches,'transfers',s.fmt(elapsed),'virtual seconds')
    def test_deadlines(self):
        for duration,expected in [(2880*s.UNIT-1,3),(2880*s.UNIT,0),(3600*s.UNIT,0)]:
            self.assertEqual(s.score('4',duration/s.UNIT,2),expected)
        t=[900*s.UNIT]
        desk=s.Desk(3,'12345678',None,clock=lambda:t[0],wall=lambda:t[0])
        desk.t0=desk.w0=0;desk.begun=False;desk.n=10
        self.assertEqual(desk.guard(),t[0])
        t[0]+=1
        with self.assertRaisesRegex(s.Stop,'GO'):desk.guard()
        desk.begun=True;t[0]=3600*s.UNIT
        with self.assertRaisesRegex(s.Stop,'한 시간'):desk.guard()
        desk.w0=2*s.UNIT
        with self.assertRaisesRegex(s.Stop,'시계'):desk.guard()
    def test_reject(self):
        for pc,answer in [(5,'bad'),(3,'wrong')]:
            events=[];seen=[]
            d=s.Desk(pc,'12345678',lambda *args:events.append(args),lambda *a:answer,seen.append)
            d.streak=2
            with self.assertRaises(s.Stop):d.series()
            self.assertEqual(events[-1][-1],0)
            self.assertFalse(any(x.startswith('다음 PC') for x in seen))
    def test_no_admin(self):
        with patch.object(s.sys.stdin,'isatty',return_value=True),patch.object(s.sys.stdout,'isatty',return_value=True),patch.object(s,'normal',return_value=False):
            self.assertEqual(s.main([]),1)
    def test_time_only(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(s,'HERE',Path(tmp)):
            a=s.Log(3)
            try:a(1,'걷기·처리 포함 전체',2879999999999,1)
            finally:a.out.close()
            with a.file.open(encoding='utf-8-sig') as fp:
                self.assertEqual(list(csv.reader(fp))[1],['연습','1','3','걷기·처리 포함 전체','2879.999999999','1'])
    def test_transfer(self):
        for reply,count in [(True,3),(False,11)]:
            lines=s.message('12345678/1',reply)
            self.assertEqual(len(lines),count)
            self.assertTrue(all(len(x)==64 for x in lines[1:-1]))
            self.assertNotEqual(lines,s.message('12345678/2',reply))
            self.assertEqual(lines[0].split()[-1],s.digest(''.join(lines[1:]).encode()))
    def test_distinct(self):
        self.assertEqual(len({s.code('12345678/'+str(t)+'/'+str(j)) for t in range(1,4) for j in range(1,42)}),123)

if __name__=='__main__':unittest.main()
