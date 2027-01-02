import csv
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import practice
import seats
from seats import Round, Stop, UNIT, Sheet

class Trial(unittest.TestCase):
    def make(self,mode='2',node='1',fault='',role=None):
        self.notes=[]
        self.keys=[]
        self.tick=0
        code=mode+node+'1'+'1700000100'+'7582'
        def later(seconds):
            self.tick+=round(seconds*UNIT)
        def respond(label,hidden=False):
            self.keys.append(label)
            later(1)
            if fault=='timeout' and len(self.keys)==1:later(299)
            if fault=='margin' and label.startswith('SIGN'):later(235 if r.boot else 178)
            if 'AGENTS STOPPED' in label and fault=='k1':return 'STOP'
            if label.startswith('원본 1'):return '0'*16 if fault=='typo' else r.ref[:8]+r.ref[-8:]
            if label.startswith('PC4 원본'):
                return '0'*64 if fault in ('typo','correct') and '전체 입력 1' not in r.marks else r.ref
            if 'TYPO' in label:return 'TYPO' if fault=='correct' else ''
            if label.startswith('대상 이름'):return r.slot
            if label.startswith('SIGN'):return label if fault!='sign' else 'WRONG'
            if hidden:return 'DEMO-ONLY!7x' if fault!='password' else 'WRONG'
            if '결과 번호' in label:
                if fault=='ticket':return '1,2-000000'
                if label.startswith('PC4'):
                    a=r.marks['서명 확인']
                    return r.ticket('PC4',a if fault!='early' else 0,a+500000000)
                return r.ticket('대상',r.marks['배치']+UNIT//4,r.marks['배치']+UNIT//2)
            if 'GO node' in label:return 'GO '+('node5' if fault=='wrong-go' else r.slot)
            if '재개 Enter' in label and fault=='resume':return 'again'
            return ''
        r=Round(code,respond,self.notes.append,lambda:self.tick,lambda:1700000000*UNIT+self.tick,later)
        if role:r.linux(role)
        else:r.pc5(12)
        return r

    def test_all_pc5(self):
        for m,slots in [('2','1234'),('3','12345')]:
            for n in slots:
                r=self.make(m,n)
                self.assertEqual(sum('재개 Enter' in x for x in self.keys),1)
                self.assertEqual([x for x in self.keys if x.startswith('SIGN')],['SIGN node'+n if m=='2' else 'SIGN'])
                self.assertEqual('173' in r.marks,n=='5')
                lines=next(x for x in self.notes if '여덟 줄 모두' in x).splitlines()[1:]
                self.assertEqual(len(lines),8)
                self.assertEqual(''.join(x[3:] for x in lines),r.ref)
                if m=='3':self.assertLess(r.marks['전체 입력 1'],r.marks['눈 대조'])
    def test_before_approval(self):
        for mode in '23':
            with self.assertRaisesRegex(Stop,'K1 확인 오입력'):self.make(mode,'1','k1')
            self.assertFalse(any('원본 1번' in k or 'PC4 원본' in k or 'SIGN' in k for k in self.keys))
            self.assertFalse(any('여덟 줄' in k for k in self.notes))
        with self.assertRaisesRegex(Stop,'발행 전 중단'),patch.object(seats,'new_code') as issue:
            try: seats.series('3','4','1',60,12,lambda *args:'STOP')
            finally: issue.assert_not_called()
    def test_linux(self):
        for mode in '23':
            for node in '1234':
                r=self.make(mode,node,role=node)
                self.assertEqual(sum('GO node' in l for l in self.keys),1)
                self.assertIn('대상 결과',r.marks)
            self.make(mode,'1',role='3' if mode=='2' else '4')
            self.assertTrue(any('발행 원본' in s for s in self.notes))
            with self.assertRaisesRegex(Stop,'GO 오입력'):self.make(mode,'2','wrong-go','2')
            with self.assertRaisesRegex(Stop,'기한 초과'):self.make(mode,'2','timeout','2')
    def test_incorrect(self):
        for mode in '23':
            for fault,message in [('typo','오입력|불일치'),('timeout','기한 초과'),('sign','오입력'),
                                  ('password','오입력'),('resume','오입력'),('margin','여유 부족'),('ticket','다른 회차')]:
                with self.subTest(mode=mode,fault=fault),self.assertRaisesRegex(Stop,message):
                    self.make(mode,'1',fault)
        with self.assertRaisesRegex(Stop,'PC4 확인 순서'):self.make('3','4','early')
        self.assertIn('전체 입력 2',self.make('3','1','correct').marks)
    def test_sheet_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd=os.getcwd()
            try:
                os.chdir(tmp)
                for n,values in enumerate(([240*UNIT]*3,[UNIT,240*UNIT+1])):
                    sheet=Sheet('2','1','1')
                    with patch.object(Round,'pc5',side_effect=values):
                        def run():seats.series('2','1','1',120,12,lambda *a:'',lambda *a:None,sheet)
                        if n:
                            with self.assertRaisesRegex(Stop,'240초 초과'):run()
                        else:run()
                    with open(sheet.name,encoding='utf-8-sig') as f: data=list(csv.reader(f))
                    self.assertEqual(data[-1][-1],'0' if n else '3')
                    self.assertEqual(data[-1][-2],'240.000000001' if n else '240')
            finally:os.chdir(cwd)
    def test_two_windows(self):
        for mode in ('2','3'):
            code=mode+'11'+'1700000100'+'7582'
            def window(values,show):
                tick=[0]
                def later(seconds):tick[0]+=int(seconds*UNIT)
                def read(label,hidden):
                    wait,answer=next(values)
                    later(wait)
                    return answer
                return Round(code,read,show.append,lambda:tick[0],lambda:1700000000*UNIT+tick[0],later)
            issuer,linux,screen=[],[],[]
            origin=window(iter([(50,''),(1,'')]),issuer)
            origin.linux(origin.source)
            target=window(iter([(65,'GO node1'),(1,'')]),linux)
            target.linux('1')
            ref=origin.ref
            delivered=next(l.split()[-1] for l in linux if l.startswith('대상 결과 번호'))
            if mode=='2':
                inputs=[(3,''),(1,''),(1,''),(4,''),(2,ref[:8]+ref[-8:]),(1,'SIGN node1'),(5,'DEMO-ONLY!7x')]
            else:
                inputs=[(3,''),(1,''),(8,ref),(4,''),(1,'node1'),(1,'SIGN'),(5,'DEMO-ONLY!7x')]
            inputs.extend([(1,''),(32,''),(1,''),(400,delivered)])
            if mode=='3':
                inputs.append((20,next(l.split()[-1] for l in issuer if l.startswith('PC4 결과 번호'))))
            pc=window(iter(inputs),screen)
            self.assertEqual(pc.pc5(12),68*UNIT)
            self.assertGreater(pc.elapsed(),300*UNIT)

    def test_mismatch(self):
        r=self.make()
        with self.assertRaisesRegex(Stop,'회차 번호'): Round('25'+'0'*15)
        with self.assertRaisesRegex(Stop,'다른 PC'): self.make('3','1',role='2')
        r.wall=lambda:0
        with self.assertRaisesRegex(Stop,'시계 변경'):r.elapsed()
    def test_old(self):
        for mode in '14':
            last=[]
            def reply(_):
                s=last[-1]
                if '가상 서명 응답' in s:return s.split()[-1]
                if '복사해' in s:return last[-2].split()[-1]
                if 'START FIVE' in s:return 'START FIVE'
                if 'Enter' in s:return ''
                return s.split()[-1]
            with patch.object(practice.time,'sleep',lambda t:None):
                self.assertEqual(practice.drill(mode,'1',reply,lambda *a:last.append(' '.join(a)),lambda:0,lambda:0),0)
        self.assertEqual(practice.score('4',2880,2),0)

if __name__=='__main__':unittest.main(verbosity=2)
