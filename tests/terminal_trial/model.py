from pathlib import Path
p=Path('tests/integration/model_import_trial.py')
s=p.read_text()
i=s.index('    workers[-1].replica.write_bytes')
j=s.index('def test_recovery_and_fencing',i)
s=s[:i]+'''    from termtest import shell,run
    import re
    tag="saintvision-control-plane"
    token=tmp_path/"synthetic"
    token.write_text(a.jwt.token("importer"))
    token.chmod(0o600)
    config.chmod(0o600)
    env=dict(os.environ, INV_BUSINESS_DSN=business, INV_RUNTIME_DSN=a.e.runtime,
             INV_RECOVERY_EPOCH=a.e.epoch)
    mounts={tmp_path.parent,a.path,Path(a.jwt.path).parent}
    for path in a.client_files.values():
        mounts.add(Path(path).parent)
    paths=[d for d in mounts if not any(m in d.parents for m in mounts)]
    assert all(p.is_absolute() and p not in [Path('/'),Path('/tmp'),Path.home()] for p in paths)
    subprocess.run(['docker','run','-d','--rm','--network','host','--name',tag,
                    '--user',f'{os.getuid()}:{os.getgid()}','--entrypoint','sleep',
                    '-e','INV_RUNTIME_DSN','-e','INV_BUSINESS_DSN','-e','INV_RECOVERY_EPOCH',
                    '-v',f'{config}:/run/saintvision/api.json:ro',
                    *[v for d in paths for v in ('-v',f'{d}:{d}:ro')],'trial-api','300'],
                    env=env,check=True,capture_output=True)
    try:
        c=shell()
        private=Path.cwd().parent/"synthetic-trial"
        private.mkdir(mode=0o700)
        run(c,245,Path.cwd(),private)
        for w in workers:
            NodeObservation(a.e.db,a.client).poll(w.node)
        run(c,4093,a.e.project,a.body["modelId"],"synthetic-test-only",token,confirm=a.body["modelId"])
        dst,=private.glob("model.*/registration.json")
        result=json.loads(dst.read_text())
        assert result["verified"] and result["nodeIds"]==sorted(w.e.node for w in workers)
        assert a.e.runs.get(a.e.tenant,result["sourceRunId"])["state"]=="succeeded"
        print("signed registration checked")
    finally:
        token.unlink()
        subprocess.run(["docker","stop",tag],check=True,capture_output=True)


'''+s[j:]
p.write_text(s)
