"""The trial's own list: the noise of the real list, and only what this small trial needs."""
import json, sys
from pathlib import Path
doc = json.loads((Path(__file__).resolve().parents[1] / "rehearsal-allow.json").read_bytes())
e = lambda id, machine, kind, what, *change: dict(id=id, machine=machine, kind=kind, what=what, change=list(change), category="virtual-pc", reason="needed by the small trial of the guard")
doc["recipes"], doc["reaches"], doc["joined"] = [], [], []
if sys.argv[2] == "closed":
    doc["channels"] = "0" * 64
doc["standins"], doc["services"] = [], []
doc["allow"] = [e("db", "pc3", "container", "trial-postgres", "made") | {"runs": {"image": "postgres:16-alpine", "command": ["docker-entrypoint.sh", "postgres"], "network": "bridge"}}, e("db-role", "pc3", "db-role", "trial-postgres/postgres", "made"), e("db-list", "pc3", "db-grant", "trial-postgres/database:*", "made"), e("db-public", "pc3", "db-grant", "trial-postgres/postgres:schema:public", "made"),
                e("issuance-volume", "pc3", "volume", "trial-issuance", "made"), e("engine-volume", "pc3", "volume", "trial-engine", "made"), e("db-volume", "pc3", "volume", "trial-pg", "made"), e("image", "pc3", "image", "trial-plain:latest@machine", "made"), e("image-more", "pc3", "image", "trial-more:latest@*", "made"), e("db-image", "pc3", "image", "postgres:16-alpine@*", "made"),
                e("issuance", "pc5", "mount", "/etc/saintvision<-trial-issuance", "made"), e("engine-store", "pc2", "mount", "/var/lib/docker<-trial-engine", "made"), e("engine-whole", "pc2", "setting", "privileged", "made"), e("engine-start", "pc2", "setting", "start:dockerd --storage-driver=vfs --iptables=false --ip6tables=false --bridge=none", "made"),
                e("db-schema", "pc3", "db-schema", "trial-postgres/*", "made"), e("db-server", "pc3", "db-role", "trial-postgres/server:*", "made") | {"stage": "machines"}, e("db-files", "pc3", "file", "/var/lib/docker/volumes/trial-pg*", "made"),
                e("engine-pid", "pc2", "file", "/run/docker.pid", "made"), e("engine-sock", "pc2", "file", "/run/docker.sock", "made"), e("docker-config", "pc3", "env", "DOCKER_CONFIG", "made"), e("engine-folder", "pc2", "file", "/opt/containerd", "made"), e("engine-folders", "pc2", "file", "/opt/containerd/*", "made"),
                e("engine-volumes", "pc2", "file", "/var/lib/docker/volumes", "made"), e("rules", "pc3", "network", "firewall rules", "changed") | {"stage": "machines"}, e("db-process", "pc3", "process", "trial-postgres:postgres", "started"), e("engine-net-host", "pc2", "network", "host", "made"), e("engine-net-none", "pc2", "network", "none", "made"), e("engine-child", "pc2", "process", "containerd", "started")]
doc["allow"] += [e("start-" + pc, pc, "setting", "start:sleep 7200", "made") for pc in ("pc1", "pc4", "pc5")] + [e("net-" + pc, pc, "setting", "network:bridge", "made") for pc in ("pc1", "pc2", "pc4", "pc5")]
if sys.argv[2] == "reach":
    doc["reaches"] = [dict(block="906", machine="pc4", places=[dict(kind="file", what="{FAR}/{NAME}", change=["made"])], reason="puts one file on another machine")]
    doc["allow"] += [e("box", "pc3", "container", "trial-box", "made") | {"runs": {"image": "trial-plain", "command": ["sleep", "900"], "network": "none"}},
                     e("right", "pc3", "file", "/srv/host-one/made", "mode") | {"final": {"mode": "640"}}]
if sys.argv[2] in ("clean", "late", "closed"):
    doc["allow"] += [e("out2", "pc2", "value", "901:OUT", "made"), e("out3", "pc3", "value", "901:OUT", "made"), e("key", "pc2", "file", "/srv/trial-key", "made")]
Path(sys.argv[1]).write_text(json.dumps(doc))
