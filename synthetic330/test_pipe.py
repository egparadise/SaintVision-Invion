from pathlib import Path
import sys,os
sys.path.insert(0,str(Path(__file__).parent))
import offline
fprs=['A'*40,'B'*40]
status='[GNUPG:] DECRYPTION_OKAY\n[GNUPG:] GOODMDC\n[GNUPG:] DECRYPTION_KEY '+' '.join(fprs)+' u\n'
def run(lines,rc=0,rc2=0):
    src=[sys.executable,'-IB','-c',f"import sys; sys.stderr.write('x'*131072+'\\n'+{lines!r}); sys.stdout.buffer.write(b'a'*200000); sys.exit({rc})"]
    dst=[sys.executable,'-IB','-c',f"import sys; print(len(sys.stdin.buffer.read()));sys.exit({rc2})"]
    return offline.pipe(src,dst,fprs).strip()
assert run(status)==b'200000'
for bad in [(status,1),(status,0,1),(status.replace('GOODMDC','BADMDC'),),(status.replace('A'*40,'C'*40),)]:
    try:run(*bad)
    except ValueError:continue
    raise RuntimeError
print('WINDOWS_PIPE_OK')
