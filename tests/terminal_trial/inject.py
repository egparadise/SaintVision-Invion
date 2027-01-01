from pathlib import Path
p=Path('tests/integration/test_role_gateway_live.py')
s=p.read_text()
i=s.index('        token = a.jwt.token')
s=s[:i]+'        from termtest import gateway as terminal\n        terminal(live_root,CERTS,container)\n'+s[i:]
i=s.index('        rolled_back = gateway.rollback_portal(')
j=s.index('        assert b"synthetic-applied" not',i)
p.write_text(s[:i]+'        terminal(live_root,CERTS,container,backup)\n'+s[j:])

p=Path("tests/integration/test_project_execution_provisioning.py")
p.write_text(p.read_text()+"\n\ndef test_terminal_limits(op):\n    from termtest import limits\n    limits(op.e,Path.cwd().parent)\n")
