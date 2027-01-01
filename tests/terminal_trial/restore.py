from pathlib import Path
p=Path('tests/pg_pc3_restore.py')
s=p.read_text().replace('21d1c2a36332247922126e2c146c614503d91af6','c34b6577cce419c1d336641d18ff825305efff36')
i=s.index('        proc = subprocess.run(["bash"')
j=s.index('    backup, restore = ',i)
s=s[:i]+'''        from termtest import shell,run,blocks as commands
        c=shell()
        c.timeout=300
        commands[steps[-1]]="echo RESULT_''BEGIN\\n"+command
        out=run(c,steps[-1])
        c.close(force=True)
        assert not subprocess.check_output(["git", "-C", tools, "status", "--porcelain", "--ignored", "--", "tools"])
        return out.split("RESULT_BEGIN")[-1]

'''+s[j:]
p.write_text(s)
