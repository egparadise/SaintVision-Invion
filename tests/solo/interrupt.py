import json, sys, os
from pathlib import Path
import move68 as m
assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
p=Path(sys.argv[1])
r=json.loads((p/'ref.json').read_bytes())
manifest=json.loads((p/'backup/manifest.json').read_bytes())
engine=m.create_engine('postgresql+psycopg://',creator=m.connect)
with engine.begin() as conn:
    c=conn.connection.driver_connection
    m.settings(c)
    m.forward(c,conn,r,manifest,sys.argv[2])
    assert m.revision(c)==m.NEXT
    os._exit(66)
