"""Show, then install, only the programs that NB-225b found missing on PC1. Nothing installed is changed, nothing restarts."""
import hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

SOURCE = Path("/etc/apt/sources.list.d/ubuntu.sources")
import platform
o = platform.freedesktop_os_release()
suite = o.get("VERSION_CODENAME")
pair = (o.get("ID"), o.get("VERSION_ID"), suite, sys.version_info[:2])
if pair not in {("ubuntu", "24.04", "noble", (3, 12)), ("ubuntu", "26.04", "resolute", (3, 14))}:
    raise SystemExit("STOP: unsupported PC1 OS or Python")
py = "python%d.%d" % sys.version_info[:2]
venv = py + "-venv"
WANTED = {"git": ("git", r"1:2\.43\.0-"), "jq": ("jq", r"1\.7\.1-"), "openssl": ("openssl", r"3\.0\.13-"), "curl": ("curl", r"8\.5\.0-"),
          "age": ("age", r"1\.1\.1-"), "age-keygen": ("age", r"1\.1\.1-"), "python3.12-venv": ("python3.12-venv", r"3\.12\.3-")}
if suite == "resolute":
    WANTED = {"git": ("git", r"1:2\.53\.0-"), "jq": ("jq", r"1\.8\.1-"), "openssl": ("openssl", r"3\.5\.5-"), "curl": ("curl", r"8\.18\.0-"),
              "age": ("age", r"1\.2\.1-"), "age-keygen": ("age", r"1\.2\.1-"), venv: (venv, r"3\.14\.4-")}
ACTION = rb"\b(systemctl|invoke-rc\.d|deb-systemd-invoke|service|restart|start-stop-daemon|reboot|shutdown)\b"


def need(ok, reason):
    if not ok:
        raise SystemExit("STOP: " + reason)


def run(*args, **more):
    r = subprocess.run(list(map(str, args)), text=True, stdin=subprocess.DEVNULL, capture_output=True, env=dict(os.environ, **more))
    need(r.returncode == 0, args[0] + " failed: " + (r.stderr.strip().splitlines() or ["no message"])[-1][:200])
    return r.stdout


def packages():
    """What is installed. Settings left behind by a package that was taken away do not count."""
    rows = (x.split("\t") for x in run("dpkg-query", "-W", "-f=${Package}\t${Architecture}\t${Version}\t${db:Status-Abbrev}\n").splitlines())
    return {name + ("" if arch in ("amd64", "all") else ":" + arch): (version, state) for name, arch, version, state in rows if state[1] != "c"}


def missing():
    """The same questions as line 15 of NB-225b."""
    out = [c for c in WANTED if c != venv and subprocess.run(["/bin/sh", "-c", 'command -v "$1" >/dev/null', "sh", c]).returncode]
    if subprocess.run(["/usr/bin/" + py, "-IBc", "import venv, ensurepip"], capture_output=True).returncode:
        out.append(venv)
    return out


def running():
    """What must not restart: the computer, Docker and its containers, SSH."""
    units = run("systemctl", "show", "-p", "Id,MainPID,ActiveEnterTimestampMonotonic", "docker.service", "containerd.service", "ssh.service")
    boxes = run("docker", "ps", "-q", "--no-trunc").split() if subprocess.run(["systemctl", "-q", "is-active", "docker.service"]).returncode == 0 else []
    boxes = run("docker", "inspect", "--type", "container", "-f", "{{.Id}} {{.State.StartedAt}} {{.RestartCount}}", *boxes).splitlines() if boxes else []
    return Path("/proc/sys/kernel/random/boot_id").read_text(), units, sorted(boxes), os.path.exists("/run/reboot-required")


def guard(files):
    """apt gives this the files it is about to hand to dpkg. Anything but exactly these contents ends apt before dpkg starts."""
    return ("#!/usr/bin/python3 -IB\nimport hashlib,sys\nfound=sorted(hashlib.sha256(open(l.rstrip('\\n'),'rb').read()).hexdigest() for l in sys.stdin)\n"
            f"sys.exit(found!={sorted(files)!r})\n")


def works():
    for command, flag in (("git", "--version"), ("jq", "--version"), ("openssl", "version"), ("curl", "--version"), ("age", "--version"), ("age-keygen", "--version")):
        print("TOOL_OK", command, run(command, flag).splitlines()[0][:60])
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        run("/usr/bin/" + py, "-IB", "-m", "venv", d)
        run(d + "/bin/python", "-IB", "-m", "pip", "check")
    print("TOOL_OK", py, "venv")


def main(told, approval):
    need(os.geteuid() == 0 and (approval == "preview" or re.fullmatch("[0-9a-f]{64}", approval)), "root, and preview or the approved 64 letters")
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LC_ALL="C", DEBIAN_FRONTEND="noninteractive", NEEDRESTART_MODE="l", NEEDRESTART_SUSPEND="1")
    need(run("dpkg", "--print-architecture").strip() == "amd64", "not Ubuntu amd64")
    need(SOURCE.is_file() and not SOURCE.is_symlink(), "Ubuntu source missing")
    for section in re.split(r"\n\s*\n", SOURCE.read_text()):
        lines = [s for s in section.splitlines() if s.strip() and not s.startswith("#")]
        if not lines:
            continue
        need(all(": " in s and not s[0].isspace() for s in lines), "not an approved Ubuntu source")
        f = dict(s.split(": ", 1) for s in lines)
        need(len(f) == len(lines) and set(f) == {"Types", "URIs", "Suites", "Components", "Signed-By"} and f["Types"] == "deb"
             and f["Signed-By"] == "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
             and re.fullmatch(r"https?://(?:[a-z]{2}\.)?(?:archive|security)\.ubuntu\.com/ubuntu/?", f["URIs"])
             and set(f["Suites"].split()) <= {suite + x for x in ("", "-security", "-updates", "-backports")}, "not an approved Ubuntu source")
    need(not run("dpkg", "--audit").strip(), "a package is half installed")
    lack = missing()
    need(set(told.split()) - {"-"} == set(lack), "NB-225b and this PC differ. missing now: " + (" ".join(lack) or "-"))
    for c in WANTED:
        if c not in lack:
            print("KEEP", c)
    if not lack:
        works()
        print("NO_ADDITIONS pc1")
        return
    names, before, alive = sorted({WANTED[c][0] for c in lack}), packages(), running()
    need(not set(names) & set(before), "a package is there but its program is not")
    with tempfile.TemporaryDirectory(prefix="sv-apt-", dir="/var/tmp") as tmp:
        work = Path(tmp)
        for d in ("lists/partial", "debs/partial"):
            (work / d).mkdir(parents=True)
        plain = work / "plain"  # only for reading the lists: none of this PC's own hooks runs
        plain.write_text('Dir::Etc::parts "/dev/null";\nDir::Etc::main "/dev/null";\n')
        apt = ["apt-get", "-o", f"Dir::Etc::sourcelist={SOURCE}", "-o", "Dir::Etc::sourceparts=-", "-o", f"Dir::State::lists={tmp}/lists", "-o", f"Dir::Cache::archives={tmp}/debs",
               "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=", "-o", "APT::Sandbox::User=root", "-o", "APT::Get::AllowUnauthenticated=false",
               "--no-remove", "--no-upgrade", "--no-install-recommends"]
        run(*apt, "-o", "APT::Update::Error-Mode=any", "update", APT_CONFIG=str(plain))  # Ubuntu's signature is checked here

        def plan():
            said = run(*apt, "-s", "install", *names).splitlines()
            new = {}
            for s in said:
                if s.startswith(("Remv ", "Purg ")):
                    need(False, "would remove: " + s[5:80])
                if s.startswith("Inst "):
                    m = re.fullmatch(r"Inst ([a-z0-9.+-]+) \((\S+) .*", s)
                    need(m and m[1] not in before and m[1] not in new, "would change an installed package: " + s[5:80])
                    new[m[1]] = m[2]
            need(set(names) <= set(new) and all(s.split()[1] in new for s in said if s.startswith("Conf ")), "unexpected plan")
            return new
        new = plan()
        for c in lack:
            need(re.match(WANTED[c][1], new[WANTED[c][0]]), "not the fixed release: " + WANTED[c][0] + " " + new[WANTED[c][0]])
        exact = [n + "=" + v for n, v in sorted(new.items())]
        run(*apt, "--download-only", "-y", "install", *exact)
        seen = {}
        for deb in sorted((work / "debs").glob("*.deb")):
            name, version = (run("dpkg-deb", "-f", deb, k).strip() for k in ("Package", "Version"))
            digest = hashlib.sha256(deb.read_bytes()).hexdigest()
            listed = re.findall(r"(?m)^SHA256: ([0-9a-f]{64})$", run("apt-cache", *apt[1:-3], "show", name + "=" + version))
            need(name not in seen and new.get(name) == version and set(listed) == {digest}, "not the signed file: " + name)
            seen[name] = [version, digest]
            need(not re.search(r"/(?:systemd/(?:system|user)|init\.d|cron\.[a-z]+)/\S", run("dpkg-deb", "-c", deb)), "a service or job in " + name)
            control = work / ("control-" + name)
            run("dpkg-deb", "-e", deb, control)
            for script in ("preinst", "postinst", "prerm", "postrm"):
                f = control / script
                need(not f.exists() or not re.search(ACTION, f.read_bytes()), "a service action in " + name)
        need(set(seen) == set(new), "incomplete download")
        for n, (v, h) in sorted(seen.items()):
            print("ADD", n, v, h)
        digest = hashlib.sha256(json.dumps(["pc1", suite, seen], sort_keys=True).encode()).hexdigest()
        if approval == "preview":
            print("CHECK_ADDITIONS pc1", digest)
            return
        need(approval == digest and plan() == new and packages() == before, "the list is not the approved one. Nothing was installed")
        check = work / "guard"
        check.write_text(guard(h for _, h in seen.values()))
        check.chmod(0o700)
        try:  # from here on this PC may have changed, whatever goes wrong
            run(*apt, "-o", "DPkg::Pre-Install-Pkgs::=" + str(check), "--no-download", "-y", "install", *exact)
            after = packages()
            need({k: v for k, v in after.items() if k in before} == before and {k: v[0] for k, v in after.items() if k not in before} == new
                 and not run("dpkg", "--audit").strip(), "the packages differ from the list")
            need(running() == alive, "Docker, a container, SSH or the restart mark changed")
            need(not missing(), "a program is still missing")
            works()
        except BaseException as e:
            why = str(e).removeprefix("STOP: ") if isinstance(e, SystemExit) else type(e).__name__
            raise SystemExit("STOP: CHANGE_UNKNOWN pc1. Do not install again and do not remove anything. Report this line: " + why) from None
    print("KEPT", len(before), "packages. Docker, its running containers and SSH not restarted")
    print("ADDITIONS_INSTALLED pc1", digest)


if __name__ == "__main__":
    need(len(sys.argv) == 3, "two values")
    main(*sys.argv[1:])
