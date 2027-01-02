"""CI only. Real observer loop and probe INSERT, synthetic transport and DB adapter."""
import os,signal,threading,contextlib,psycopg
from psycopg.rows import dict_row
from inv.observer_worker import ObservationWorker
class Fixture:
    recovery_epoch=os.environ['EPOCH']
    @contextlib.contextmanager
    def transaction(self,tenant):
        with psycopg.connect(os.environ['FIXTURE'],row_factory=dict_row) as c:
            yield c
assert os.environ['DATABASE'].startswith('inv_test_')
worker=ObservationWorker(Fixture(),None)
worker.observer.channels.snapshot=lambda *a,**kw:None
stop=threading.Event()
signal.signal(signal.SIGTERM,lambda *a:stop.set())
while not stop.is_set():
    worker.once(os.environ['TRAINING'])
    with open("/tmp/probe","w") as f:f.write("alive")
    stop.wait(0.02)
