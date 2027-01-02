"""Confirm the original Windows OpenSSH exec request. Never execute the received text."""
import os, sys, time, socket, shlex, threading, tempfile, subprocess, hashlib
from pathlib import Path
import paramiko
import pc1_delivery as x
assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.name=="nt"
host=paramiko.RSAKey.generate(2048)
key=paramiko.RSAKey.generate(2048)
seen=[]
class Printed(paramiko.ServerInterface):
    def check_channel_request(self,kind,chanid):
        return paramiko.OPEN_SUCCEEDED if kind=="session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
    def get_allowed_auths(self,user):
        return "publickey"
    def check_auth_publickey(self,user,k):
        return paramiko.AUTH_SUCCESSFUL if user=="trial" and k==key else paramiko.AUTH_FAILED
    def check_channel_exec_request(self,channel,command):
        seen.append(command)
        return True
with tempfile.TemporaryDirectory() as d,socket.socket() as srv:
    srv.bind(("127.0.0.1",0))
    port=srv.getsockname()[1]
    srv.listen(1)
    srv.settimeout(20)
    def listen():
        with srv.accept()[0] as conn,paramiko.Transport(conn) as s:
            s.add_server_key(host)
            s.start_server(server=Printed())
            channel=s.accept(15)
            for _ in range(100):
                if seen: break
                time.sleep(.1)
            channel.send_exit_status(0)
            channel.close()
            time.sleep(.5)
    th=threading.Thread(target=listen,daemon=True)
    th.start()
    p=Path(d)
    key.write_private_key_file(str(p/'trial'))
    account=subprocess.check_output(['whoami'],text=True).strip()
    subprocess.run(['icacls.exe',str(p/'trial'),'/inheritance:r','/grant:r',account+':F'],check=True,stdout=subprocess.DEVNULL)
    subprocess.run(['icacls.exe',str(p/'trial'),'/remove:g','*S-1-3-4'],check=True,stdout=subprocess.DEVNULL)
    subprocess.run(['icacls.exe',str(p/'trial'),'/setowner',account],check=True,stdout=subprocess.DEVNULL)
    subprocess.run(['icacls.exe',str(p/'trial')],check=True)
    (p/'host').write_text(f'[127.0.0.1]:{port} ssh-rsa {host.get_base64()}\n',encoding='ascii')
    request='/usr/bin/python3 -ISB -c '+shlex.quote(x.RECEIVER)
    exe=Path(os.environ['SystemRoot'])/'System32/OpenSSH/ssh.exe'
    cmd=[exe,'-T','-F','none','-p',str(port),'-i',p/'trial','-oIdentitiesOnly=yes','-oIdentityAgent=none','-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oUserKnownHostsFile=host','-oGlobalKnownHostsFile=none','trial@127.0.0.1',request]
    subprocess.run(cmd,cwd=d,timeout=25,check=True)
    th.join(10)
    assert seen==[request.encode()]
    print("WINDOWS_SSH_EXACT",len(seen[0]),hashlib.sha256(seen[0]).hexdigest())
