"""Exercise native Linux trust, CRL, resolver and HTTPS discovery in a disposable runner."""
from pathlib import Path
import hashlib,http.server,json,os,ssl,subprocess,sys,tempfile,threading
if os.getenv("GITHUB_ACTIONS")!="true":raise SystemExit(2)
tool=Path(__file__).with_name("client-trust.py").resolve()
root=Path(tempfile.mkdtemp());os.chdir(root)
def run(*args):subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
run("openssl","req","-x509","-newkey","rsa:2048","-nodes","-subj","/CN=Fixture Root","-days","1","-addext","basicConstraints=critical,CA:TRUE","-keyout","ca.key","-out","ca.pem")
run("openssl","req","-new","-newkey","rsa:2048","-nodes","-subj","/CN=login.fixture.invalid","-keyout","leaf.key","-out","req")
Path("index").touch();Path("serial").write_text("01\n");Path("crlnumber").write_text("01\n")
Path("openssl.cnf").write_text("""[ca]
default_ca=CA
[CA]
certificate=ca.pem
private_key=ca.key
database=index
serial=serial
crlnumber=crlnumber
new_certs_dir=.
default_md=sha256
default_days=1
default_crl_days=1
policy=policy
x509_extensions=server
[policy]
commonName=supplied
[server]
subjectAltName=DNS:login.fixture.invalid
basicConstraints=CA:FALSE
extendedKeyUsage=serverAuth
""")
def ca(*args):run("openssl","ca","-config","openssl.cnf","-batch",*args)
ca("-in","req","-out","leaf.pem","-notext");ca("-gencrl","-out","crl.pem")
run("sudo","cp","ca.pem","/usr/local/share/ca-certificates/field-trial.crt");run("sudo","update-ca-certificates")
subprocess.run(["sudo","tee","-a","/etc/hosts"],input=b"\n127.0.0.1 login.fixture.invalid\n",stdout=subprocess.DEVNULL,check=True)
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        self.send_response(200);self.end_headers()
        self.wfile.write(json.dumps({"issuer":issuer,"jwks_uri":issuer+"/protocol/openid-connect/certs"} if self.path.endswith("openid-configuration") else {"keys":[{"kid":"fixture"}]}).encode())
server=http.server.HTTPServer(("127.0.0.1",0),Handler)
issuer=f"https://login.fixture.invalid:{server.server_port}/realms/fixture"
tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain("leaf.pem","leaf.key")
server.socket=tls.wrap_socket(server.socket,server_side=True);threading.Thread(target=server.serve_forever,daemon=True).start()
def pin(p):return hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(p).read_text())).hexdigest()
c=dict(issuer=issuer,address="127.0.0.1",root="ca.pem",crl="crl.pem",root_sha256=pin("ca.pem"),leaf_sha256=pin("leaf.pem"),kids=["fixture"])
def check(c,ok):
    Path("client.json").write_text(json.dumps(c))
    env={k:v for k,v in os.environ.items() if k.lower() not in ("http_proxy","https_proxy","all_proxy")}
    status=subprocess.run([sys.executable,str(tool),"client.json"],env=env,capture_output=True).returncode
    assert (status==0)==ok
check(c,True);check(c|{"address":"127.0.0.2"},False);check(c|{"kids":["foreign"]},False)
ca("-revoke","leaf.pem");ca("-gencrl","-out","crl.pem");check(c,False)
print("SYSTEM_TRUST_REAL_DNS_PATH_AND_REVOKED_CERT_REFUSAL_PASS")

