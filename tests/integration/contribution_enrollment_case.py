"""Disposable Linux rehearsal with real Go mTLS, PostgreSQL, owner API and screen sample route."""
from functools import partial
import hashlib
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from s12_acceptance_case import (approval, call, deployment, first_sample, heartbeats, node_runtime,
                                 register_node_and_offer, remote, storage)
from contribution_journey import register, finish
from contribution_host_double import host_double
import node_contribution_enrollment as enrollment


@pytest.mark.postgres
def test_pending_through_screen_sample(deployment, tmp_path, monkeypatch):
    a = deployment
    f = a.node
    register_node_and_offer(a)
    request = partial(call, a)
    cid = register(request, a.e.node)
    folder = Path("/contribution")
    file = folder / "data.bin"
    data = b"synthetic contributed bytes\n" * 64
    with file.open("xb") as stream:
        stream.write(data)
    h = host_double(a, cid, tmp_path / "host", monkeypatch)
    with psycopg.connect(a.e.owner, autocommit=True) as conn:
        def invoke(action, **kwargs):
            return enrollment.execute(conn, SimpleNamespace(action=action, **kwargs))

        request_args = dict(root=h.root, previous_root=h.previous_root, contribution=cid)
        with monkeypatch.context() as patch:
            patch.setattr(enrollment, "create", lambda **kwargs: (_ for _ in ()).throw(InterruptedError()))
            with pytest.raises(InterruptedError):
                invoke("prepare", **request_args)
        assert not h.running()
        h.source.rename(h.source.with_name("absent"))
        assert invoke("cancel", confirm=None, **request_args)["stage"] == "cancelled"
        assert h.running()
        h.source.with_name("absent").rename(h.source)
        h.root.rename(h.root.with_name("cancelled"))
        h.root.mkdir()
        prepared = invoke("prepare", **request_args)
        assert invoke("prepare", **request_args) == prepared
        h.sign()
        with pytest.raises(ValueError, match="official pause required"):
            enrollment.require_paused(h.root)
        args = dict(root=h.root, confirm=prepared["sha256"])
        h.source.rename(h.source.with_name("replaced"))
        h.source.mkdir()
        with pytest.raises(ValueError, match="folder changed"):
            invoke("install", **args)
        h.source.rmdir()
        h.source.with_name("replaced").rename(h.source)
        with monkeypatch.context() as patch:
            real = enrollment.replace

            def interrupt(path, *values):
                real(path, *values)
                if path.name == "layout.json":
                    raise InterruptedError()

            patch.setattr(enrollment, "replace", interrupt)
            with pytest.raises(InterruptedError):
                invoke("install", **args)
        assert invoke("install", **args)["stage"] == "awaiting-sample"
        assert invoke("install", **args)["stage"] == "awaiting-sample"

        def activate(plan, options):
            assert plan["registration"]["contribution_id"] == cid
            request("POST", f"/v1/storage/contributions/{cid}/activation", {}, status=200)

        monkeypatch.setattr(enrollment, "activate_owner", activate)
        with heartbeats(a):
            run = request("POST", a.base + "/runs", {}, status=201).json()["runId"]
            tls = f.client_files
            args.update(ca=tls["ca_file"], cert=tls["certificate_file"], key=tls["key_file"],
                        project=a.project, run=run, path=file.name, size=len(data), sha256="0"*64)
            with pytest.raises(ValueError, match="signed sample differs"):
                invoke("activate", **args)
            args["sha256"] = hashlib.sha256(data).hexdigest()
            assert invoke("check", **args)["stage"] == "sample-confirmed-pending"
            assert invoke("activate", **args)["stage"] == "active"
            assert invoke("activate", **args)["stage"] == "active"
            finish(request, a.base, cid, len(data),
                   lambda location: first_sample(a, folder, cid, 1, location, len(data)))
