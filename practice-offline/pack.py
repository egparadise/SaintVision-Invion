"""Build deterministic owner archive and run tests against the extracted code."""
import hashlib, pathlib, subprocess, sys, tempfile, zipfile
here=pathlib.Path(__file__).resolve().parent
dest=here/'pc5-practice.zip'
names=['README.md','PRACTICE.md','practice.py','seats.py']
with zipfile.ZipFile(dest,'w') as z:
    for name in names:
        info=zipfile.ZipInfo(name,(2027,1,3,0,0,0))
        info.create_system=3
        info.external_attr=0o100644<<16
        z.writestr(info,(here/name).read_bytes())
with tempfile.TemporaryDirectory() as work:
    folder=pathlib.Path(work)
    with zipfile.ZipFile(dest) as z:
        assert z.namelist()==names and z.testzip() is None
        z.extractall(work)
    (folder/'test_seats.py').write_bytes((here/'test_seats.py').read_bytes())
    subprocess.run([sys.executable,'-I','-B','-X','utf8','test_seats.py'],cwd=work,check=True)
print('OFFLINE PRACTICE PASS',hashlib.sha256(dest.read_bytes()).hexdigest())
