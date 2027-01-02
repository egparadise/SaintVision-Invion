"""Execute the supplied shell text. Only fill operator blanks."""
from pathlib import Path
import re,os,json,subprocess as sp,shlex,sys,time,hashlib
kit=Path(__file__).resolve().parent
blocks=json.loads((kit/'blocks.json').read_bytes())
def fill(i,*args):
 values=iter(args)
 out=re.sub(r"'<[^'\n]+>'",lambda _:shlex.quote(str(next(values))),blocks[i])
 assert next(values,None) is None and not re.search(r"'<[^'\n]+>'",out)
 return out
def paste(stage,s,expected,answer='',bad=False):
 begin=time.monotonic()
 cmd=['bash','-eu','-c',s]
 if os.environ.get('PASTE_IN_CONTAINER')=='1':cmd=['docker','exec','-i','field-shell',*cmd]
 result=sp.run(cmd,input=answer,text=True,capture_output=True,env=dict(PATH='/usr/bin:/bin',HOME='/root',LC_ALL='C.UTF-8'))
 if stage=='229d-mismatch':
  assert result.returncode==1 and 'STOP frozen identity' in result.stderr and 'BASE_PROFILE_OK' not in result.stdout
 if stage=='229d-missing':
  assert result.returncode==1 and result.stderr.count('AT_FROZEN_TEST')==1 and 'CANDIDATE_INPUT_OK' not in result.stdout
 if not ((result.returncode!=0)==bad and (bad or expected in result.stdout)):
  print('BLOCK_STOP',stage,result.returncode,re.findall(r'MOVE_STOP [A-Za-z]+|STOP 229d \w+|STOP target \w+|S3_BEFORE_91_STOP \w+|line \d+|[A-Za-z]+Error|Permission denied|dubious ownership|not found|FATAL|not a git repository',result.stdout+result.stderr)[-6:],file=os.fdopen(3,'w',closefd=False),flush=True)
  raise RuntimeError(stage)
 print('PASTE',stage,expected,round(time.monotonic()-begin,2),file=os.fdopen(3,'w',closefd=False),flush=True)
 return result.stdout.strip().split()[-1] if result.stdout.strip() else ''
def initial(repo,ini,auth,bundle,ref,refpin):
 sha=sp.check_output(['git','-C',repo,'rev-parse','HEAD'],text=True).strip()
 return fill(0,kit,repo,sys.executable,sha,ini,auth,bundle,ref,refpin)
