import asyncio, hashlib, re, ssl, subprocess as sp
from pathlib import Path
from aiohttp import web, ClientSession, TCPConnector

async def main():
    cert = Path("certs").resolve()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert/"portal.crt", cert/"portal.key")
    release = asyncio.Event()
    async def serve(request):
        if request.path == "/healthz":
            return web.Response(text="ready")
        assert request.host == "cp.sv.lan"
        trace = request.headers["traceparent"]
        assert re.fullmatch("00-[0-9a-f]{32}-[0-9a-f]{16}-00",trace)
        if request.path.endswith("/events"):
            response = web.StreamResponse(headers={"Content-Type":"text/event-stream"})
            await response.prepare(request)
            await response.write(b"data: one\n\n")
            await asyncio.wait_for(release.wait(),8)
            await response.write(b"data: two\n\n")
            return response
        if "/terminal" in request.path:
            sock = web.WebSocketResponse()
            await sock.prepare(request)
            await sock.send_str(await sock.receive_str())
            await sock.close()
            return sock
        if request.method == "PUT":
            return web.Response(text=hashlib.sha256(await request.read()).hexdigest())
        return web.json_response([request.transport.get_extra_info("peername")[1],trace])
    app=web.Application(client_max_size=18*1024**2)
    app.router.add_route("*","/{path:.*}",serve)
    runner=web.AppRunner(app)
    await runner.setup()
    gateway=sp.check_output(["docker","network","inspect","bridge","--format","{{(index .IPAM.Config 0).Gateway}}"],text=True).strip()
    template=Path("deploy/intranet/portal/conf.d/upstream.conf").read_text()
    (cert/"upstream.conf").write_text(template.replace("cp.sv.lan:443",gateway+":19443"))
    await web.TCPSite(runner,gateway,19443,ssl_context=tls).start()
    name="portal-check"
    cmd=["docker","run","--rm","--network","bridge","--cap-drop","ALL","--read-only","--tmpfs","/tmp:mode=1777",
         "-v",f"{cert}:/etc/nginx/certs:ro","-v",f"{cert}/upstream.conf:/etc/nginx/conf.d/upstream.conf:ro",
         "--entrypoint","nginx","portal:test"]
    sp.run(cmd+["-t"],check=True)
    sp.run(cmd[:2]+["--name",name,"-d","-p","127.0.0.1:80:80","-p","127.0.0.1:443:443"]+cmd[2:]+["-g","daemon off;"],check=True)
    try:
        ctx=ssl.create_default_context(cafile=str(cert/"portal.crt"))
        ctx.minimum_version=ssl.TLSVersion.TLSv1_3
        url="https://portal.sv.lan"
        async with ClientSession(connector=TCPConnector(ssl=ctx,limit=1)) as c:
            for i in range(50):
                try:
                    async with c.get(url+"/healthz") as x:
                        assert await x.text()=="OK"
                    break
                except OSError:
                    await asyncio.sleep(.2)
            else: raise RuntimeError("portal timeout")
            async with c.get(url+"/gateway-healthz") as x:
                assert await x.text()=="ready",x.status
            async def ping():
                async with c.get(url+"/v1/ping") as x:
                    assert x.status==200,x.status
                    return await x.json()
            a,b=await ping(),await ping()
            assert a[0]==b[0] and a[1]!=b[1]
            print("TLS13_UPSTREAM_REUSE_TRACE_OK",flush=True)
            async with c.get(url+"/v1/projects/p/runs/r/events") as x:
                assert await asyncio.wait_for(x.content.readuntil(b"\n\n"),4)==b"data: one\n\n"
                release.set()
                assert await x.read()==b"data: two\n\n"
            for path in ("/v1/terminal/ws","/v1/workspaces/w/terminals/t"):
                async with c.ws_connect(url+path) as ws:
                    await ws.send_str("terminal echo")
                    assert await ws.receive_str()=="terminal echo"
            print("LIVE_SSE_TWO_TERMINALS_OK",flush=True)
            part=url+"/v1/projects/prj_"+"A"*26+"/storage/uploads/12345678-1234-1234-1234-123456789abc/parts/1"
            data=b"0123456789abcdef"*1048576
            async with c.put(part,data=data) as x:
                assert await x.text()==hashlib.sha256(data).hexdigest(),x.status
            async with c.put(part,data=data+b"x",expect100=True) as x:
                assert x.status==413,x.status
            print("PART_16M_AND_OVER_OK",flush=True)
            for path in ("/callback","/approval-callback"):
                async with c.get("http://portal.sv.lan"+path+"?code=test-only",allow_redirects=False) as x:
                    assert x.status==301 and x.headers["Location"]==url+path+"?code=test-only"
                async with c.get(url+path+"?code=test-only") as x:
                    assert x.status==200 and b"/auth-config.js" in await x.read()
                    assert "no-store" in x.headers["Cache-Control"]
            print("LOGIN_REDIRECT_AND_CALLBACKS_OK")
    finally:
        sp.run(["docker","stop",name],check=True)
        await runner.cleanup()

asyncio.run(asyncio.wait_for(main(),120))
