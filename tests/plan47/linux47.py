"""Isolated Linux filesystem checks. Only the clock and plan generator are substitutes."""
import os, tempfile
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from test_plan47 import Tests, fp, auth, tool

if not (os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
        and os.environ.get('GITHUB_REF')=='refs/heads/ci/codex/field-linkage' and os.geteuid()==0):
    raise SystemExit('hosted Linux only')

os.umask(0o077)
for successor in (False,True):
    case=Tests()
    case.setUp()
    with tempfile.TemporaryDirectory(dir='/root') as tmp:
        home=Path(tmp)
        result=home/'handover'/'plan-full'
        fp.folder(result.parent)
        args=SimpleNamespace(previous=home/'prior.json' if successor else None, requester=None,
                             public=home,evidence=home,dsn_file=home/'trial.dsn')
        def generate(a,name,*cmd):
            assert name=='founding_prepare.py' and cmd[0]=='plan'
            assert ('--previous' in cmd)==successor
            if successor:
                assert cmd[-2:]==('--previous',args.previous)
            folder=fp.folder(cmd[cmd.index('--out')+1])
            for n,raw in case.original.items():
                fp.append(folder/n,raw)
        with patch.multiple(tool,STORE=home/'archive',OUT=result,product=generate,clock=lambda *_:case.t):
            op=tool.make(fp,auth,args)
            revised,_,before=tool.verify(fp,auth,args,op)
            assert before==case.original and op==case.op and revised!=before
            assert [p.name for p in tool.STORE.iterdir()]==[op]
            with case.assertRaises(ValueError):
                tool.make(fp,auth,args)
            occupied=fp.folder(home/'occupied')
            staged=fp.folder(home/'staged')
            with case.assertRaises(OSError):
                tool.publish(staged,occupied)
            assert staged.exists() and occupied.exists()
            for name in tool.FILES:
                path=result/name
                path.write_bytes(before['plan.json'] if name=='plan.json' else b'{}')
                with case.assertRaises(ValueError):
                    tool.verify(fp,auth,args,op)
                path.write_bytes(revised[name])
            path=result/'plan.json'
            os.link(path,home/'link')
            with case.assertRaises(ValueError):
                tool.verify(fp,auth,args,op)
            (home/'link').unlink()
            fp.append(result/'plan-signatures.json',b'{}')
            with case.assertRaises(ValueError):
                tool.verify(fp,auth,args,op)
            (result/'plan-signatures.json').unlink()
            fp.append(tool.STORE/op/'register.started',b'once')
            with case.assertRaises(ValueError):
                tool.verify(fp,auth,args,op)
            print('FILESYSTEM_CHECKED', 'previous-argument' if successor else 'initial-argument')
