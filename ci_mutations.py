from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
here=Path(__file__).resolve().parent
original=(here/"release_gate.py").read_text()
mutations=[
 ("source_observer"," and old[\"observer\"] == {}",""),
 ("binding",'need(all(validation[k] == a[k] for k in ("backup","source","candidate")))','pass'),
 ("duplicate_key","need(key not in out)","pass"),
 ("version",'type(a["version"]) is int and a["version"] == 1 and ',''),
 ("inventory_keys",'need(set(obj) == {"backup","database","protected","observer"})','pass'),
 ("empty_protected",' and bool(obj["protected"])',''),
 ("addition_keys",' and set(approved) == ADDITIONS','')]
for case,before,after in mutations:
    assert original.count(before)==1
    with tempfile.TemporaryDirectory() as folder:
        for name in ("test_release_gate.py","test_review_gates.py"):
            shutil.copy(here/name,folder)
        (Path(folder)/"release_gate.py").write_text(original.replace(before,after))
        p=subprocess.run([sys.executable,"-B","-m","unittest","test_review_gates.ReviewCases.test_"+case],cwd=folder,capture_output=True,text=True)
        assert p.returncode==1 and "ValueError not raised" in p.stderr,(case,p.stderr)
        print("MUTATION_REJECTED",case)

