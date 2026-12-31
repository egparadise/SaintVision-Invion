"""Read only bounded Docker fields. Never dump container environment or logs."""
import hashlib
import re
import subprocess


def require(condition):
    if not condition:
        raise ValueError("live deployment differs")


def docker(*args):
    return subprocess.run(["docker", *args], timeout=25, check=True, capture_output=True).stdout


def observe(source):
    names = ("control-plane", "worker", "observer", "postgres", "minio")
    fmt = '{{.Id}}|{{.State.StartedAt}}|{{.State.Status}}|{{.Image}}|{{index .Config.Labels "org.opencontainers.image.revision"}}|{{index .Config.Labels "com.docker.compose.project"}}'
    def snapshot():
        instances, images, projects, revisions = {}, {}, set(), set()
        for name in names:
            cid, started, status, image, revision, project = docker(
                "container", "inspect", "--format", fmt, "saintvision-"+name
            ).decode().strip().split("|")
            require(status == "running" and re.fullmatch("[a-f0-9]{64}", cid))
            require(re.fullmatch("sha256:[a-f0-9]{64}", image))
            require(project and project != "<no value>")
            projects.add(project)
            if name in ("control-plane", "worker", "observer"):
                revisions.add(revision)
            instances[name] = dict(id=cid, started=started)
            images[name] = image
        require(len(projects) == 1 and revisions == {source})
        return dict(instances=instances, deployment=dict(source=revisions.pop(), images=images, project=projects.pop()))
    result = snapshot()
    cid = result["instances"]["control-plane"]["id"]
    pins = {}
    for field, kind in (("policy","policy"),("targets","target")):
        path = "/app/contracts/release-acceptance-"+kind+"-registry-v1.json"
        raw = docker("exec", "--user", "65532:65532", cid, "cat", path)
        require(raw)
        pins[field] = hashlib.sha256(raw).hexdigest()
    require(snapshot() == result)
    result["deployment"].update(pins)
    return result


def same_interval(before, after):
    require(before == after)
