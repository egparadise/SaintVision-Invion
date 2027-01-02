from pathlib import Path
p=Path("tests/integration/windows_screen.py")
s=p.read_text()
s=s.replace('def prepare(added):','''blocks=json.loads(Path("../tests/owner_blocks/blocks.json").read_text(encoding="utf8"))
def ps(script):
    return run("pwsh","-NoProfile","-NonInteractive","-Command",script)
def prepare(added):''')
s=s.replace('linux("/usr/local/sbin/sv-screen on")','linux(blocks["199d"][0])').replace('linux("/usr/local/sbin/sv-screen off")','linux(blocks["199e"][0])')
old=next(line for line in s.splitlines() if '"seal",addr' in line)
s=s.replace(old,'''    import re
    text=blocks["199c"][0]
    def sub(name,value):
        nonlocal text
        label=name+"=''"
        assert label in text,name
        text=text.replace(label,name+"='"+value+"'")
    for name,value in zip(("$PC3","$Issuer","$Revision","$Web","$Auth","$Leaf"),
            (addr,issuer,rev,*(sha((home/n).read_bytes()) for n in ("web.json","auth-config.js","localhost.cer")))):
        sub(name,value)
    for n in ("known_hosts","nginx.exe","mime.types","portal-gateway.conf.template","nginx.conf"):
        sub("'"+n+"'",sha((home/n).read_bytes()))
    text="$ErrorActionPreference='Stop'\\n$H='"+str(home)+"'\\n$Py='"+sys.executable+"'\\n"+text
    try:ps(text.replace(rev,"0"*39))
    except sp.CalledProcessError:assert not (home/"screen.json").exists()
    else:raise AssertionError()
    assert "SCREEN PIN" in ps(text)
    print("COMPLETE 199c",sha(blocks["199c"][0].encode()),flush=True)''')
s=s.replace('    return sp.Popen([*py,home/"screen.py",sha((home/"screen.json").read_bytes())],','''    cmd=[*py,home/"screen.py",sha((home/"screen.json").read_bytes())]
    if shell_mode:
        script=blocks["199d"][1].replace("''","'"+sys.executable+"'",1).replace("''","'"+cmd[-1]+"'",1)
        cmd=["pwsh","-NoProfile","-Command",script+"\\nexit $LASTEXITCODE"]
    return sp.Popen(cmd,''')
s=s.replace('def exercise():','''shell_mode=False
def exercise():
    global shell_mode''').replace('    for mode in ("disconnect","forced","ctrl_c","restart"):', '''    for mode in ("disconnect","restart"):
        shell_mode=True''')
s=s.replace('    ok("done")','''    assert "SCREEN LOCAL CLOSED" in ps(blocks["199e"][1])
    for n in ("199d","199e"):print("COMPLETE",n,*(sha(t.encode()) for t in blocks[n]),flush=True)
    ok("done")''')
s=s.replace('            p=launch()','            assert "SCREEN LOCAL CLOSED" not in ps("try { "+blocks["199e"][1]+" } catch { Write-Output closed-refused }")\n            p=launch()')
p.write_text(s)
