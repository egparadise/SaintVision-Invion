"""Exercise wrapper contracts separately from the actual field-side tools."""
from linux import *
import shutil
base=Path("/root/copy")
(base/"fieldtrial").mkdir(parents=True)
for name in ["s12.py","s14.py","renewal_step.py"]:
    shutil.copyfile("owner/tests/field_c19/"+name,base/"fieldtrial"/name)
stub=base/"capture"
stub.write_text("""#!/usr/bin/python3
from pathlib import Path
import os,sys,json
assert sys.argv[1:]==json.loads(os.environ["EXPECT"])
Path("/root/seen").write_text(os.getcwd())
sys.exit(int(os.environ.get("FAIL","0")))
""")
stub.chmod(0o700)
seen=Path("/root/seen")
h="a"*64
slot="node2"
op=str(uuid.uuid4())
def exercise(n,opts,args,invalid):
    os.environ.update(EXPECT=json.dumps(["-B",*args]))
    for wrong,fail in [(True,False),(False,True),(False,False)]:
        text=B[n][0]
        for k,v in dict(opts,python=stub,**{}).items():
            if wrong and k==invalid:v="!"
            text,count=re.subn(r"(?m)^\$"+k+r" = '<[^']+>'",lambda m:"$"+k+" = '"+str(v)+"'",text)
            assert count==1,k
        os.environ.update(FAIL=str(int(fail)))
        result=sp.run(["pwsh","-NoProfile","-Command",text],capture_output=True,timeout=30)
        assert bool(result.returncode)==(wrong or fail),n
        assert seen.exists()!=wrong
        if seen.exists():
            assert seen.read_text()==str(opts.get("copy",opts.get("repo")))
            seen.unlink()
    print("WRAPPER",n,sha(B[n][0].encode()),flush=True)
common=dict(copy=base,slot=slot,batch=h)
exercise("139",common,[str(base/"fieldtrial/s14.py"),"install",slot,h],"slot")
exercise("142b",dict(common,request=h),[str(base/"fieldtrial/s14.py"),"sign",slot,h,h],"request")
for step in ("install","finalize"):
    exercise("187",dict(common,step=step),[str(base/"fieldtrial/renewal_step.py"),step,h,slot],"step")
exercise("168",dict(copy=base,operation=op,sha=h),[str(base/"fieldtrial/s12.py"),op,h],"operation")
args=dict(repo=Path.cwd(),founding="/root/example",sha=h,image="sha256:"+h,expires="2030-01-01T00:00:00Z")
exercise("152",args,["tools/node_layout_fleet.py","--first","--founding",args["founding"],"--sha256",h,
                     "--image",args["image"],"--expires",args["expires"]],"sha")
