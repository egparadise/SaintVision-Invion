from termtest import *
def record(msg):
    with open('/var/lib/terminal-labels','a') as stream:
        print(msg,file=stream)
def block(c,n,*a):
    record('start '+str(n))
    run(c,n,*a)
    record('terminal '+str(n)+' 0')
def prove(cycle):
    private=cycle.output/'term-test'
    private.mkdir(mode=0o700)
    normal=cycle.worker.parents[2]
    node,worker=next(iter(cycle.workers.items()))
    c=shell()
    block(c,245,root,private)
    block(c,255,normal,cycle.state,cycle.bundle)
    block(c,296,node,sys.executable,cycle.worker.parent,worker,normal,private)
    import secrets
    nonce=secrets.token_hex(32)
    block(c,1833,nonce)
    block(c,2521,nonce)
    old=set(private.glob('out.*'))
    proofs=private/'samples'
    proofs.mkdir()
    for name,path in cycle.workers.items():
        run(c,296,name,sys.executable,cycle.worker.parent,path,normal,private)
        block(c,1841,cycle.bundle,nonce)
        folder,=set(private.glob('out.*'))-old
        old.add(folder)
        shutil.copyfile(folder/(name+'.json'),proofs/(name+'.json'))
    block(c,1847,proofs,nonce)
    path,=private.glob('out.*/checked.json')
    block(c,1865,node,path)
    assert len(list(private.glob('out.*/*.permit')))==1
    record('fleet completed')
    c.close(force=True)
