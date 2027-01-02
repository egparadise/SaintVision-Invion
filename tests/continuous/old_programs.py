"""Synthetic old programs that behave like running ones. Disposable machines only; every name and number here is made up.

  api():    shares the PC's network, keeps an idle database connection open and holds the port the new API will need;
  screen(): restart policy given by the caller, because not every old program comes back by itself;
  login():  holds both an outside address and a loopback port before anything new starts.
"""
import os, re, subprocess, time
from old_db_shape import docker

LISTEN = r"""if command -v perl >/dev/null; then exec perl -MIO::Socket::INET -e '$s=IO::Socket::INET->new(LocalAddr=>$ARGV[0],Listen=>9,ReuseAddr=>1) or die; while(1){$c=$s->accept and close $c}' "$1"
else while :; do nc -l -s "${1%:*}" -p "${1#*:}" </dev/null >/dev/null; done; fi"""


def held(address):
    for _ in range(40):
        rows = subprocess.run(["ss", "-H", "-lnt", "src", address], capture_output=True, text=True, check=True).stdout.split()
        if address in rows: return
        time.sleep(0.5)
    raise RuntimeError("nothing holds " + address)


def api(name, image, *more, port, database, password, listen="127.0.0.1:8080"):
    script = f"""(while :; do (echo 'select 1;'; sleep 86400) | psql -Xq -h 127.0.0.1 -p {port} -U postgres -d {database} >/dev/null 2>&1; sleep 1; done) &
""" + LISTEN
    box = docker("run", "-d", "--name", name, "--network", "host", "--restart", "unless-stopped", "--stop-signal", "SIGKILL", "-e", "PGPASSWORD", "-e", "PGAPPNAME=old-api", *more,
                 "--pull=never", "--entrypoint", "sh", image, "-c", script, "sh", listen, env=dict(os.environ, PGPASSWORD=password))
    held(listen)
    return box


def screen(name, image, restart):
    return docker("run", "-d", "--name", name, "--network", "none", "--restart", restart, "--stop-signal", "SIGKILL", "--pull=never", "--entrypoint", "sleep", image, "infinity")


def login(name, image, *addresses):
    publish = [x for a in addresses for x in ("-p", a + ":8443")]
    box = docker("run", "-d", "--name", name, "--restart", "unless-stopped", *publish, "--pull=never", "--entrypoint", "sh", image, "-c", LISTEN, "sh", "0.0.0.0:8443")
    for a in addresses: held(a)
    return box


def connected(run):
    """run(sql) asks the old database. True once the old API's idle connection is there."""
    for _ in range(40):
        if re.fullmatch("[1-9][0-9]*", str(run("select count(*) from pg_stat_activity where application_name='old-api' and state='idle'"))): return True
        time.sleep(0.5)
    raise RuntimeError("the old API did not connect")
