"""PC4 independent timer. Validate PC5 live pulse and alert without PC5 logging in."""
import datetime as dt,json,subprocess,sys,time
from pathlib import Path
def main(c):
    now=time.time()
    try:
        p=json.loads(subprocess.check_output(c["read_pulse"],timeout=10))
        age=now-dt.datetime.fromisoformat(__import__("re").sub(r"(\.\d{6})\d+",r"\1",p["utc"]).replace("Z","+00:00")).timestamp()
        if p["generation"]!=c["generation"] or not 0<=age<=c["max_age_seconds"] or p["writer"]!="closed" or p["guardFailed"] is not False:raise ValueError()
        status="healthy"
    except Exception:status="guard-missing-or-unhealthy"
    line=json.dumps(dict(utc=now,status=status,generation=c["generation"]))
    with Path(c["history"]).open("a",encoding="utf8") as f:
        f.write(line+"\n");f.flush();__import__("os").fsync(f.fileno())
    if status!="healthy":
        subprocess.run(c["notify"]+[status],check=True,timeout=12)
        return 2
    return 0
if __name__=="__main__":sys.exit(main(json.loads(Path(sys.argv[1]).read_text())))
