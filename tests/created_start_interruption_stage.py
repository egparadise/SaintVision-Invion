"""Three-transition stage with genuine process loss before/after Docker starts the approved CID."""
import dis
import json
import os
from pathlib import Path
import runpy
import secrets
import signal
import subprocess
import sys

from fixed_renewal_interruptions import inspect,stable


def trace_main(program, point, marker, argv):
    def trace(frame,event,value):
        if (frame.f_code.co_name=="docker_action" and Path(frame.f_code.co_filename)==program.with_name("node_fixed_runtime.py")
                and frame.f_locals.get("action")=="start"):
            after=event=="return" and dis.opname[frame.f_code.co_code[frame.f_lasti]] in ("RETURN_VALUE","RETURN_CONST")
            if (point=="before" and event=="call") or (point=="after" and after):
                with marker.open("xb") as out:
                    out.write(point.encode())
                    out.flush()
                    os.fsync(out.fileno())
                os.kill(os.getpid(),signal.SIGKILL)
        return trace
    sys.argv=[str(program),*argv]
    sys.path.insert(0,str(program.parent))
    sys.settrace(trace)
    runpy.run_path(str(program),run_name="__main__")


def run():
    import five_fleet_regular_cycle as helpers
    from five_fleet_initial import run as transition
    request=json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0 and request["stageIndex"]==1
    assert not os.path.samefile("/proc/self/ns/mnt","/proc/1/ns/mnt")
    work=Path(request["workspace"]).resolve()
    assert work.is_relative_to("/var/lib") and request["command"]=="three-transition"
    checks=[]
    actual=helpers.checked_json

    def exercise(program,*args):
        if Path(program).name!="node_created_start.py" or len(checks)>=2:
            return actual(program,*args)
        point=("before","after")[len(checks)]
        opts=dict(zip(args[::2],map(Path,args[1::2])))
        root=opts["--worker-root"]
        binding=json.loads((root/"fixed-host.json").read_bytes())
        grant=json.loads(opts["--approval"].read_bytes())
        new,old=grant["container"],grant["previous"]
        before=inspect(new)
        predecessor=inspect(old)
        assert new!=old and before["State"]["Status"]=="created" and not predecessor["State"]["Running"]
        config=stable(before)
        def retained_old():
            data=inspect(old)
            assert stable(data)==stable(predecessor) and not data["State"]["Running"]
        directory=Path(binding["stateSource"])
        assert directory.is_relative_to(work)
        sentinel=directory/("fixture-retained-"+secrets.token_hex(12))
        payload=secrets.token_bytes(32)
        with sentinel.open("xb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        ident=sentinel.stat().st_ino
        marker=work/("created-start-killed-"+point)
        result=subprocess.run([sys.executable,__file__,"kill",str(program),point,str(marker),*map(str,args)],
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=120)
        assert result.returncode==-signal.SIGKILL and marker.read_bytes()==point.encode()
        assert (root/"initial-created-start.json").is_file() and not (root/"initial-created-start.done").exists()
        assert inspect(new)["State"]["Status"]==("created" if point=="before" else "running")
        retained_old()
        first=actual(program,*args)
        assert first=={"started":True,"container":new} and actual(program,*args)==first
        after = inspect(new)
        if stable(after) != config:
            out = Path("/var/lib/transition-interruption/diagnostic.log")
            with out.open("a") as trace:
                for area in ("Id", "Image", "Mounts", "Config", "HostConfig"):
                    if before[area] != after[area]:
                        print("inspect difference",area,file=trace)
                        if area in ("Config","HostConfig"):
                            for key in sorted(set(before[area])|set(after[area])):
                                if key.isascii() and key.isalnum() and before[area].get(key)!=after[area].get(key):
                                    print("docker field",area,key,file=trace)
        assert stable(after)==config and after["State"]["Running"]
        retained_old()
        assert sentinel.stat().st_ino==ident and sentinel.read_bytes()==payload
        assert (root/"initial-created-start.done").is_file()
        checks.append(point)
        return first

    # Hook only the test harness' launch helper. Every measured command runs
    # the unchanged packaged executable, and the existing stage obtains its signed receipt.
    helpers.checked_json=exercise
    try:
        result=transition(request)
    finally:
        helpers.checked_json=actual
    assert checks==["before","after"] and result["status"]=="PASS"
    helpers.publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),result)


if __name__=="__main__":
    if sys.argv[1:2]==["kill"]:
        trace_main(Path(sys.argv[2]).resolve(),sys.argv[3],Path(sys.argv[4]),sys.argv[5:])
    else:
        run()
