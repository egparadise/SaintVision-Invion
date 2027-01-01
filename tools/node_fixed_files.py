"""Public credential I/O for a verified fixed-layout host. Private keys are never published."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import secrets
import stat
import sys
import time

from node_transition_approval import require

NAMES = {"signer.pub":("config","launch-signer.pub"),"ca.pem":("config","client-ca.pem"),"node-cert.pem":("config","node-cert.pem"),
         "node-key.pem":("config","node-key.pem"),"peer-policy.json":("state","peer-policy.json")}


class PublicationPending(ValueError):
    """An expected prior floor or an independently identified Go rename is still visible."""


def stable_read(sample, *, timeout=2):
    """Return the second matching read. Only a positively identified transition permits a retry."""
    deadline = time.monotonic() + timeout
    prior = None
    while True:
        try:
            key, value = sample()
        except PublicationPending:
            if time.monotonic() >= deadline:
                raise
            prior = None
            time.sleep(0.025)
            continue
        require(time.monotonic() <= deadline, "stable read deadline exceeded")
        if prior is not None:
            require(prior == key, "two consecutive reads differ")
            return value
        prior = key


MARKER = ".sv-founding-id"


def marker_object(fd, *, create=False):
    from node_transition_approval import digest
    root = os.fstat(fd)
    if create:
        try:
            os.stat(MARKER, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            # Publish only a complete random marker. Losing the process leaks no staging link.
            tmp = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o400, dir_fd=fd)
            try:
                os.fchmod(tmp, 0o400)
                os.fchown(tmp, 0, 0)
                require(os.write(tmp, secrets.token_bytes(32)) == 32, "short marker")
                os.fsync(tmp)
                os.link("/proc/self/fd/"+str(tmp), MARKER, dst_dir_fd=fd, follow_symlinks=True)
                os.fsync(fd)
            finally:
                os.close(tmp)
    src = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        st = os.fstat(src)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0 and st.st_nlink == 1
                and st.st_dev == root.st_dev and stat.S_IMODE(st.st_mode) == 0o400
                and st.st_size == 32, "invalid founding marker")
        raw = os.read(src,33)
        named = os.stat(MARKER, dir_fd=fd, follow_symlinks=False)
        require(len(raw)==32 and os.path.samestat(named,st)
                and named.st_ctime_ns == st.st_ctime_ns == os.fstat(src).st_ctime_ns, "changed marker")
        return dict(inode=root.st_ino,markerInode=st.st_ino,markerSha256=digest(raw))
    finally:
        os.close(src)


def verify_directory(fd, binding, role):
    info = os.fstat(fd)
    expected = binding[role+"Object"]
    actual = marker_object(fd) if "journalObject" in binding else [info.st_dev,info.st_ino]
    require(actual == expected and info.st_uid == (0 if role=="config" else 1000)
            and not info.st_mode & 0o022, "signed directory identity or permissions changed")


@contextmanager
def directory(binding,role):
    path=Path(binding[role+"Source"])
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    fd=os.open("/",flags)
    try:
        for name in path.parts[1:]:
            child=os.open(name,flags,dir_fd=fd)
            os.close(fd)
            fd=child
        verify_directory(fd,binding,role)
        info=os.fstat(fd)
        yield fd
        require(os.path.samestat(info,path.lstat()),"directory changed during operation")
    finally:
        os.close(fd)


class DisplacedFloor(ValueError):
    """Only the publication waiter may compare the detached, previously pinned bytes."""

    def __init__(self, prior, target):
        super().__init__("journal floor identity changed")
        self.prior = prior
        self.target = target


def floor_identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def floor_check(ok, reason):
    if not ok:
        print("worker-observer floor-" + reason, file=sys.stderr)
        raise ValueError("fixed credential changed")


def _floor_metadata(info):
    floor_check(stat.S_ISREG(info.st_mode), "type")
    floor_check(info.st_uid == 1000, "owner")
    floor_check(stat.S_IMODE(info.st_mode) == 0o600, "mode")
    floor_check(0 < info.st_size <= 65536, "length")


def _read_floor(fd, name, src, info):
    # The open descriptor pins the original inode even if Go already unlinked it.
    _floor_metadata(info)
    floor_check(info.st_nlink in (0, 1), "links")
    with os.fdopen(src, "rb", closefd=False) as stream:
        raw = stream.read(65537)
    bound = os.stat(name, dir_fd=fd, follow_symlinks=False)
    after = os.fstat(src)
    _floor_metadata(after)
    floor_check(len(raw) == info.st_size == after.st_size, "length")
    if after.st_nlink == 0:
        if os.path.samestat(info, bound):
            # Rename between the name lookup and the closing fstat.
            bound = os.stat(name, dir_fd=fd, follow_symlinks=False)
        _floor_metadata(bound)
        floor_check(bound.st_nlink == 1, "links")
        floor_check(info.st_dev == bound.st_dev and not os.path.samestat(info, bound), "identity")
        floor_check(info.st_gid == after.st_gid == bound.st_gid, "owner")
        if info.st_nlink == 0:
            floor_check(info.st_ctime_ns == after.st_ctime_ns, "ctime")
        raise DisplacedFloor(raw, floor_identity(bound))
    floor_check(info.st_nlink == after.st_nlink == bound.st_nlink == 1, "links")
    floor_check(os.path.samestat(info, bound), "identity")
    floor_check(info.st_ctime_ns == bound.st_ctime_ns == after.st_ctime_ns, "ctime")
    return raw, info


def checked_file(fd,name):
    try:
        src=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=fd)
    except OSError:
        if name == ".peer-policy":
            print("worker-observer floor-open", file=sys.stderr)
        raise
    try:
        info=os.fstat(src)
        if name == ".peer-policy":
            try:
                return _read_floor(fd, name, src, info)
            except FileNotFoundError:
                # Missing after open is never an empty initial journal.
                floor_check(False, "missing")
        require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and 0<info.st_size<=65536
                and info.st_uid in (0,1000) and not info.st_mode&0o022,"unsafe fixed credential")
        if name=="node-key.pem":
            require(info.st_uid==1000 and stat.S_IMODE(info.st_mode) in (0o600,0o400),
                    "unsafe fixed private key")
        with os.fdopen(src,"rb",closefd=False) as stream:
            raw=stream.read(65537)
        bound=os.stat(name,dir_fd=fd,follow_symlinks=False)
        after=os.fstat(src)
        require(os.path.samestat(info,bound) and after.st_nlink==1 and
                info.st_ctime_ns==bound.st_ctime_ns==after.st_ctime_ns and
                len(raw)==info.st_size==after.st_size,"fixed credential changed")
        return raw,info
    finally:
        os.close(src)


def read(binding,name):
    role,filename=NAMES[name]
    def sample():
        with directory(binding, role) as fd:
            raw, info = checked_file(fd, filename)
        return (info.st_dev, info.st_ino, info.st_ctime_ns, raw), raw
    return stable_read(sample)


def storage_policy(layout, version, fingerprint):
    """Only the channel version and DER fingerprint vary across leaf renewals."""
    from node_signed_layout import canonical
    from node_transition_approval import HEX
    require(type(version) is int and 0 < version <= 2**53-1 and HEX.fullmatch(fingerprint),
            "invalid storage channel")
    storage = layout["storage"]
    return canonical(dict(contribution_id=storage["contributionId"], root_version=storage["rootVersion"],
                          root="/contribution", channel=dict(tenant_id=layout["tenant"], node_id=layout["node"],
                          recovery_epoch=layout["epoch"], endpoint=storage["endpoint"],
                          version=version, certificate_sha256=fingerprint)))


def storage_floor(policy):
    """Match Go's NodeStorageChannel and StoragePolicyPin struct field order."""
    from node_transition_approval import digest
    doc = json.loads(policy)
    channel = doc["channel"]
    ordered = {k: channel[k] for k in (
        "tenant_id", "node_id", "recovery_epoch", "version", "endpoint", "certificate_sha256")}
    wire = json.dumps(ordered, separators=(",", ":")).encode()
    pin = dict(contributionId=doc["contribution_id"], rootVersion=doc["root_version"],
               channelVersion=channel["version"], rootSha256=digest(doc["root"].encode()),
               channelSha256=digest(wire), policySha256=digest(policy))
    return ".storage-" + doc["contribution_id"], digest(json.dumps(pin, separators=(",", ":")).encode())


def publish_storage_policy(binding, layout, version, fingerprint):
    """Caller owns the host publication lock and has verified the signed layout."""
    from node_signed_layout import canonical
    from node_transition_approval import digest
    require(binding["layout"] == digest(canonical(layout)), "storage layout digest differs")
    raw = storage_policy(layout, version, fingerprint)
    name = fingerprint + ".json"
    with directory(binding, "config") as parent:
        fd = os.open("storage-by-cert", os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC,
                     dir_fd=parent)
        try:
            info = os.fstat(fd)
            require((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, 1000, 0o750),
                    "unsafe fixed storage policy directory")
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                # An anonymous inode cannot leave a second link after a power loss.
                import ctypes
                with os.fdopen(os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o400, dir_fd=fd), "wb") as f:
                    f.write(raw)
                    f.flush()
                    os.fchown(f.fileno(), 1000, 1000)
                    os.fchmod(f.fileno(), 0o400)
                    os.fsync(f.fileno())
                    libc = ctypes.CDLL(None, use_errno=True)
                    if libc.linkat(f.fileno(), b"", fd, name.encode("ascii"), 0x1000) != 0:  # AT_EMPTY_PATH
                        raise OSError(ctypes.get_errno(), "storage policy publication refused")
            actual, item = checked_file(fd, name)
            require(actual == raw and item.st_uid == 1000 and stat.S_IMODE(item.st_mode) == 0o400,
                    "existing storage policy differs")
            os.fsync(fd)
            require(os.path.samestat(info, os.stat("storage-by-cert", dir_fd=parent, follow_symlinks=False)),
                    "storage policy directory changed")
        finally:
            os.close(fd)


def publish(binding,name,raw):
    require(name in ("node-cert.pem","peer-policy.json") and 0<len(raw)<=65536,"only public leaf or policy may be installed")
    role,filename=NAMES[name]
    with directory(binding,role) as fd:
        before,info=checked_file(fd,filename)
        if before==raw:
            return
        temp=".renew-"+secrets.token_hex(16)
        out=os.open(temp,os.O_WRONLY|os.O_NOFOLLOW|os.O_CREAT|os.O_EXCL,0o600,dir_fd=fd)
        try:
            with os.fdopen(out,"wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fchown(stream.fileno(),info.st_uid,info.st_gid)
                os.fchmod(stream.fileno(),stat.S_IMODE(info.st_mode))
                os.fsync(stream.fileno())
                current=os.stat(filename,dir_fd=fd,follow_symlinks=False)
                staged=os.stat(temp,dir_fd=fd,follow_symlinks=False)
                require(os.path.samestat(current,info) and current.st_ctime_ns==info.st_ctime_ns and
                        os.path.samestat(staged,os.fstat(stream.fileno())),"fixed publication path changed")
                os.replace(temp,filename,src_dir_fd=fd,dst_dir_fd=fd)
                os.fsync(fd)
            require(checked_file(fd,filename)[0]==raw,"published credential changed")
        finally:
            try:
                os.unlink(temp,dir_fd=fd)
            except FileNotFoundError:
                pass
