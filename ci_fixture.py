"""Disposable hosted-runner fixture; only synthetic TLS, data, containers and keys."""
from pathlib import Path
import http.server,json,ssl,subprocess as sp,sys,threading,urllib.parse,time
if __name__=="__main__":
    issuer="https://issuer.example.invalid/realms/demo"
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,obj,status=200):
            self.send_response(status);self.end_headers();self.wfile.write(json.dumps(obj).encode())
        def do_GET(self):
            if self.path.endswith("openid-configuration"):self.send(dict(issuer=issuer,authorization_endpoint=issuer+"/auth",end_session_endpoint=issuer+"/logout",token_endpoint=issuer+"/protocol/openid-connect/token",jwks_uri=issuer+"/protocol/openid-connect/certs"))
            elif self.path.endswith("certs"):self.send({"keys":[{"kid":"demo","use":"sig"}]})
            else:self.send({"state":"ready"})
        def do_POST(self):self.send({"error":"unsupported_grant_type"},400)
    other=http.server.HTTPServer(("0.0.0.0",8080),Handler)
    threading.Thread(target=other.serve_forever,daemon=True).start()
    srv=http.server.HTTPServer(("0.0.0.0",8443),Handler)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/fixture-tls/cert.pem","/fixture-tls/key.pem")
    srv.socket=ctx.wrap_socket(srv.socket,server_side=True);srv.serve_forever()

