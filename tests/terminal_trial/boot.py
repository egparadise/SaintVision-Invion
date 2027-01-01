from pathlib import Path
p=Path('tests/five_fleet_storage.py')
s=p.read_text()
i=s.index('    request = subprocess.check_output([*boot, "request"')
j=s.index('    key = load_pem_private_key',i)
s=s[:i]+'''    from termfleet import shell,block,record as progress
    import tempfile
    temp=Path(tempfile.mkdtemp(dir=s.home))
    t=shell()
    block(t,296,s.identity,sys.executable,s.worker.parent,s.root,s.home/"normal",temp)
    block(t,245,Path(__file__).resolve().parents[1],temp)
    block(t,2915)
    block(t,2872,old)
    req,=temp.glob("out.*/request.json")
    facts=json.loads(req.read_bytes())
    assert facts["container"] == inspect(s.name)["Id"] and facts["certificate"] == fingerprint
    observer.poll(node)
    access=temp/"trial"
    record(access,database._dsn.encode())
    try:
        block(t,2880,req,access,s.worker.parent)
    finally:
        access.unlink()
    grant,=temp.glob("out.*/grant.json")
    raw=grant.read_bytes()
    assert json.loads(raw)["target"]==facts
'''+s[j:]
i=s.index('    subprocess.run([*boot, "enable"')
j=s.index('    return facts',i)
s=s[:i]+'''    block(t,2893,grant,signature)
    t.close(force=True)
    progress("boot completed")
'''+s[j:]
p.write_text(s)
