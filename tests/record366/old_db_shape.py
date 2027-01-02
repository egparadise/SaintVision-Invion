"""A synthetic old database that uses none of the defaults. Disposable machines only; every name and number here is made up.

What is different from a plain `docker run -p`:
  the container shares the PC's network, so no port is published;
  the port and the socket folder are not the defaults;
  the data is in another volume at another place, and an empty volume sits at the image's default place;
  inside the PC nobody is asked for a password (ask=True: everybody is);
  the first process is postgres itself, with -D and -c settings; no Compose labels.
direct=True starts postgres without the image's entrypoint. Use as a module (start) or: old_db_shape.py NAME DATABASE PORT [--direct] [--ask]
"""
import os, subprocess, sys, time

IMAGE = "postgres@sha256:ab8380566c3ea09690a9ecaa85a59d82bfc6eb86744151a2a54335866c83a3e9"
TOP, DATA, SOCKET = "/keep", "/keep/cluster", "/var/tmp"


def docker(*args, **more):
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300, **more)
    if done.returncode:
        raise RuntimeError("docker " + " ".join(args[:2]) + ": " + done.stderr[-400:])
    return done.stdout.strip()


def wait(name, database, *at):
    for _ in range(90):
        if subprocess.run(["docker", "exec", name, "psql", *at, "-XAtwU", "postgres", "-d", database, "-c", "select 1"], capture_output=True).stdout == b"1\n":
            return
        time.sleep(1)
    raise RuntimeError("database did not start: " + name)


def start(name, database, password, port=25434, *, image=IMAGE, direct=False, ask=False, more=()):
    """Returns the full container number. From this PC: 127.0.0.1:<port>, user postgres, `password`."""
    volume, first = name + "-keep", name + "-first"
    docker("volume", "create", volume)
    env = dict(os.environ, POSTGRES_PASSWORD=password)
    docker("run", "-d", "--name", first, "-v", volume + ":" + TOP, "-e", "PGDATA=" + DATA, "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=" + database, image, env=env)
    wait(first, database, "-h", "127.0.0.1")  # the image's temporary server does not listen here
    if ask:  # the last line of the image's own file already asks
        docker("exec", first, "sed", "-i", r"/^host/s/trust$/scram-sha-256/", DATA + "/pg_hba.conf")
    docker("stop", "-t", "60", first)
    docker("rm", "-v", first)
    run = ["run", "-d", "--name", name, "--network", "host", "--restart", "unless-stopped", "-v", volume + ":" + TOP, *more]
    settings = ["-D", DATA, "-c", "listen_addresses=127.0.0.1", "-c", f"port={port}", "-c", "unix_socket_directories=" + SOCKET, "-c", "archive_mode=off"]
    if direct:
        box = docker(*run, "-u", "postgres", "--entrypoint", "postgres", image, *settings)
    else:
        box = docker(*run, "-e", "PGDATA=" + DATA, image, "postgres", *settings)
    wait(name, database, "-h", SOCKET, "-p", str(port))
    return box


if __name__ == "__main__":
    flags = set(sys.argv[4:])
    assert len(sys.argv) >= 4 and flags <= {"--direct", "--ask"}, __doc__
    print(start(sys.argv[1], sys.argv[2], os.environ["POSTGRES_PASSWORD"], int(sys.argv[3]), direct="--direct" in flags, ask="--ask" in flags))
