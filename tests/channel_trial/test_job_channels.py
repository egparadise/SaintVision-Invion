"""Offline channel checks. No site, Docker daemon, database or secret is used."""
import hashlib, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import job_channels as j

class Channels(unittest.TestCase):
    def test_two_pastes(self):
        # On Windows run the actual interactive Bash parser with pipes. No tty claims.
        bash=Path("C:/Program Files/Git/bin/bash.exe")
        shells=[]
        try:
            for value in ("A","B"):
                p=subprocess.Popen([str(bash) if bash.exists() else "/bin/bash","--noprofile","--norc","--noediting","-i"],
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
                shells.append(p)
                p.stdin.write(j.frame("v='"+value+"'\n( cat <<'HERE'\n"+value+"\nHERE\nprintf '%s\\n' \"$v\" )"))
                p.stdin.flush()
            for p,val in zip(shells,(b"A",b"B")):
                data,_=p.communicate(timeout=15)
                self.assertEqual(p.returncode,0)
                self.assertEqual(data.splitlines(),[val,val])
        finally:
            for p in shells:
                if p.poll() is None:
                    p.kill()
                    p.wait()

    @unittest.skipUnless(sys.platform=="linux","Linux dir_fd and tty")
    def test_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data=b"public\n"*160000
            pin=hashlib.sha256(data).hexdigest()
            def run(op,name,buf=b"",digest=pin):
                return subprocess.run([sys.executable,"-I","-c",j.TRANSFER,op,str(root/name),digest],
                   input=buf,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10)
            self.assertEqual(run("write","valid",data).returncode,0)
            self.assertEqual(run("read","valid").stdout,data)
            self.assertNotEqual(run("write","valid",b"replacement",hashlib.sha256(b"replacement").hexdigest()).returncode,0)
            self.assertEqual((root/"valid").read_bytes(),data)
            self.assertNotEqual(run("write","bad",data[:-1]).returncode,0)
            (root/"link").symlink_to(root)
            self.assertNotEqual(run("write","link/escape",data).returncode,0)
            self.assertEqual(sorted(p.name for p in root.iterdir()),["link","valid"])

    @unittest.skipUnless(sys.platform=="linux","Linux pty")
    def test_pair(self):
        ids={p:str(i)*64 for i,p in enumerate(("pc1","pc2","pc4","pc5"))}
        import pexpect
        with patch.object(j,"hosted"):
            c=j.attach({},ids)
            line="read -r -p 'answer: ' v </dev/tty; echo done-$v"
            with c["spawn"]("pc3",line) as a,c["spawn"]("pc3",line) as b:
                for child in (a,b):
                    child.expect_exact("answer: ",timeout=5)
                for child,v in ((b,"B"),(a,"A")):
                    child.sendline(v)
                    child.expect_exact("done-"+v,timeout=5)
                    child.expect(pexpect.EOF,timeout=5)
                    child.close()
                    self.assertEqual(child.exitstatus,0)
if __name__=="__main__":
    unittest.main()
