import asyncio
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace

import pytest

from clientflow_runtime import native_rdp_qualification_wire as wire
from clientflow_runtime import native_rdp_qualification_agent as agent
from clientflow_runtime import native_rdp_qualification_worker as worker

SID="12345678-1234-4234-8234-123456789abc"
RID="22345678-1234-4234-8234-123456789abc"


def order():
    return {"type":"native_rdp_functional_start","session_id":SID,"request_id":RID,
        "seed":"a"*64,"physical_display":{"width":2560,"height":1080},"asset_size":1234,
        "asset_sha256":"b"*64,"browser_grant":"C"*43,
        "expires_at":(datetime.now(timezone.utc)+timedelta(seconds=300)).isoformat()}


@pytest.mark.parametrize("change",["valid","expired","future","wrong_seed","wrong_uuid","bool","extra","invalid_geometry"])
def test_order_requires_exact_bounded_contract(change):
    row=order()
    if change=="expired":row["expires_at"]=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
    elif change=="future":row["expires_at"]=(datetime.now(timezone.utc)+timedelta(seconds=361)).isoformat()
    elif change=="wrong_seed":row["seed"]="bad"
    elif change=="wrong_uuid":row["request_id"]="bad"
    elif change=="bool":row["asset_size"]=True
    elif change=="extra":row["url"]="https://example.invalid"
    elif change=="invalid_geometry":row["physical_display"]["width"]=8193
    if change=="valid":assert agent.validate_order(row)==row
    else:
        with pytest.raises(ValueError):
            agent.validate_order(row)


def test_local_wire_preserves_order_and_binary_frames():
    async def run():
        complete=asyncio.Event()
        async def handler(reader,writer):
            w=wire.Wire(reader,writer)
            assert await w.expect("start",("value",))=={"type":"start","value":7}
            assert await w.recv()==bytes(range(256))*256
            await w.send({"type":"ready"})
            await w.send(b"opaque")
            await w.close()
            complete.set()
        async with await asyncio.start_server(handler,"127.0.0.1",0) as server:
            reader,writer=await asyncio.open_connection("127.0.0.1",server.sockets[0].getsockname()[1])
            w=wire.Wire(reader,writer)
            await w.send({"type":"start","value":7})
            await w.send(bytes(range(256))*256)
            assert await w.expect("ready")=={"type":"ready"}
            assert await w.recv()==b"opaque"
            await w.close()
            await complete.wait()
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_bridge_never_accepts_result_before_root_mapping(monkeypatch):
    async def run():
        class Local:
            async def recv(self):
                return {"type":"result","browser":{}}
            async def send(self,value):
                raise AssertionError("unexpected outbound")
        class Peer:
            def __aiter__(self):return self
            async def __anext__(self):
                await asyncio.Future()
        forward=asyncio.create_task(asyncio.sleep(100))
        try:
            with pytest.raises(ValueError):
                await agent.bridge(Local(),Peer(),forward,None,None,order())
        finally:
            forward.cancel()
            await asyncio.gather(forward,return_exceptions=True)
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_bridge_correlates_root_mapping_and_actual_browser_result(monkeypatch):
    async def run():
        incoming=asyncio.Queue()
        sent=[]
        peer_sent=[]
        class Local:
            async def recv(self):return await incoming.get()
            async def send(self,value):
                sent.append(value)
                if isinstance(value,dict) and value["type"]=="mapped":
                    await incoming.put(b"up")
                    await incoming.put({"type":"result","browser":{"actual":True}})
        class Peer:
            def __aiter__(self):return self
            async def __anext__(self):
                await asyncio.Future()
            async def send(self,value):peer_sent.append(value)
        async def begin(*a,**k):
            assert k["session_id"]==SID and k["request_id"]==RID
            return {"root":True}
        monkeypatch.setattr(agent,"begin_machine_native_rdp_input",begin)
        await incoming.put({"type":"begin"})
        forward=asyncio.create_task(asyncio.sleep(100))
        try:
            mapped,browser=await agent.bridge(Local(),Peer(),forward,None,None,order())
            assert mapped=={"root":True} and browser=={"actual":True}
            assert peer_sent==[b"up"] and sent[0]["type"]=="mapped"
        finally:
            forward.cancel()
            await asyncio.gather(forward,return_exceptions=True)
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_local_browser_ticket_never_accepts_foreign_or_repeated_protocol():
    class Headers:
        def __init__(self,value):self.value=value
        def get_all(self,_):return [self.value]
    token="A"*43
    ws=SimpleNamespace(subprotocol="planiq-ws-ticket",request_headers=Headers("binary,planiq-ws-ticket,"+token))
    assert worker.local_ticket(ws,token)
    ws.request_headers=Headers("planiq-ws-ticket,"+"B"*43)
    assert not worker.local_ticket(ws,token)
    ws.request_headers=Headers("planiq-ws-ticket,"+token+","+token)
    assert not worker.local_ticket(ws,token)


@pytest.mark.parametrize("change,phase",[
    ("valid",None),("no_port","debug_port_pending"),("bad_port","debug_port_invalid"),
    ("http","debug_http_pending"),("malformed","debug_targets_invalid"),
    ("extra_page","debug_page_count"),("different_page","debug_page_url"),
    ("foreign_socket","debug_socket_invalid"),("query","debug_socket_invalid")])
def test_owned_browser_startup_diagnostics_keep_exact_identity(tmp_path,monkeypatch,change,phase):
    import json
    from io import BytesIO
    page="http://localhost:12345/qualification.html"
    socket="ws://127.0.0.1:23456/devtools/page/owned"
    target={"type":"page","url":page,"id":"owned","webSocketDebuggerUrl":socket}
    targets=[target]
    if change!="no_port":
        (tmp_path/"DevToolsActivePort").write_text("bad" if change=="bad_port" else "23456\n")
    if change=="extra_page":targets.append(dict(target,id="other"))
    if change=="different_page":target["url"]="http://localhost:12345/other"
    if change=="foreign_socket":target["webSocketDebuggerUrl"]=socket.replace("127.0.0.1","example.invalid")
    if change=="query":target["webSocketDebuggerUrl"]=socket+"?secret=hidden"
    class Opener:
        def open(self,url,timeout):
            assert url=="http://127.0.0.1:23456/json/list" and timeout==1
            if change=="http":raise OSError("private details")
            return BytesIO(b"malformed" if change=="malformed" else json.dumps(targets).encode())
    monkeypatch.setattr(worker,"build_opener",lambda *_:Opener())
    if phase is None:
        assert worker.cdp_target(tmp_path,page)==socket
    else:
        with pytest.raises(worker.BrowserStartupPending) as error:
            worker.cdp_target(tmp_path,page)
        assert str(error.value)==phase


@pytest.mark.parametrize("invalid",[0,91,True,35.5])
def test_cdp_start_budget_is_bounded(invalid):
    with pytest.raises(ValueError):
        asyncio.run(worker.wait_cdp(None,None,None,startup_timeout=invalid))



@pytest.mark.parametrize("change",["valid","wrong_blank","child","foreign_url",
    "error_navigation","other_frame","wrong_loader","changed_document"])
def test_navigate_owned_browser_never_escapes_exact_document(monkeypatch,change):
    page="http://localhost:12345/qualification.html"
    blank={"id":"frame","url":"about:blank"}
    tree={"frame":blank}
    reply={"frameId":"frame","loaderId":"loader"}
    after={"frameTree":{"frame":{"id":"frame","url":page,"loaderId":"loader"}}}
    if change=="wrong_blank":blank["url"]="http://localhost:12345/other"
    if change=="child":tree["childFrames"]=[{}]
    if change=="foreign_url":page="https://example.invalid/qualification.html"
    if change=="error_navigation":reply["errorText"]="ERR_FAILED"
    if change=="other_frame":reply["frameId"]="other"
    if change=="wrong_loader":after["frameTree"]["frame"]["loaderId"]="other"
    if change=="changed_document":after["frameTree"]["frame"]["url"]="http://localhost:12345/other"
    calls=[]
    async def rpc(_socket,ident,method,params=None):
        calls.append((ident,method,params))
        if ident==1:return {"frameTree":tree}
        if ident==2:return reply
        if ident==3:return after
        raise AssertionError("Unexpected CDP method")
    monkeypatch.setattr(worker,"_rpc",rpc)
    async def run():
        identity=await worker.navigate_owned_page(None,page)
        await worker.confirm_owned_page(None,page,identity)
    if change=="valid":
        asyncio.run(run())
        assert calls==[(1,"Page.getFrameTree",None),(2,"Page.navigate",{"url":page}),
            (3,"Page.getFrameTree",None)]
    else:
        with pytest.raises(ValueError):
            asyncio.run(run())
        if change in {"wrong_blank","child","foreign_url"}:
            assert not any(c[1]=="Page.navigate" for c in calls)


def test_exercise_failure_logging_is_allowlisted_and_content_free(capsys):
    worker.report_exercise_failure("presentation_initial_fit","geometry_before_surface")
    assert capsys.readouterr().err == (
        "CLIENTFLOW_NATIVE_RDP_BROWSER_PHASE=exercise_failed "
        "step=presentation_initial_fit observation=geometry_before_surface\n")
    for step,observation in [("secret","geometry_before_surface"),
                             ("presentation_initial_fit","https://private.invalid/")]:
        with pytest.raises(ValueError):
            worker.report_exercise_failure(step,observation)
    assert capsys.readouterr().err == ""


def test_functional_exercise_reports_exact_stage_without_swallowing_failure(monkeypatch):
    import time
    from clientflow_runtime import native_rdp_browser_exercise as exercise
    reports = []
    async def presentation(self, marker, physical):
        self.step("presentation_initial_fit")
        self.observe_phase("geometry_before_scale")
        raise ValueError("private diagnostic detail")
    monkeypatch.setattr(exercise.Exercise,"presentation",presentation)
    async def run():
        with pytest.raises(ValueError,match="private diagnostic detail"):
            await exercise.exercise_native_functional(None,
                page_url="http://localhost:12345/qualification.html",
                viewer_url="http://localhost:12345/native-rdp/viewer.html",
                source=(1920,1080),seed="a"*64,physical_display=(1920,1080),
                deadline=time.monotonic()+10,diagnostic=lambda *args:reports.append(args))
    asyncio.run(run())
    assert reports == [("presentation_initial_fit","geometry_before_scale")]


@pytest.mark.parametrize("change", ["stable", "resize", "partial", "new_outer", "new_viewer"])
def test_mapping_requires_stable_complete_framebuffer_and_same_document(monkeypatch, change):
    from clientflow_runtime import native_rdp_browser_observation as obs
    page="http://localhost:12345/qualification.html"
    viewer="http://localhost:12345/native-rdp/viewer.html"
    outer={"id":"outer","loaderId":"loader","url":page}
    inner={"id":"inner","loaderId":"child","parentId":"outer","url":viewer}
    tree={"frameTree":{"frame":outer,"childFrames":[{"frame":inner}]}}
    read_count=0
    frames=0
    async def rpc(_socket,ident,method,params=None):
        nonlocal read_count,frames
        if method=="Page.getFrameTree":
            frames+=1
            if change=="new_outer" and frames>=3:
                return {"frameTree":{"frame":dict(outer,loaderId="replacement"),
                        "childFrames":[{"frame":inner}]}}
            if change=="new_viewer" and frames>=3:
                return {"frameTree":{"frame":outer,"childFrames":[
                        {"frame":dict(inner,loaderId="replacement")}]}}
            return tree
        if method=="Page.createIsolatedWorld":
            return {"executionContextId":1}
        if method=="Page.getLayoutMetrics":
            return {"cssVisualViewport":{"pageX":0,"pageY":0,"clientWidth":2400,
                    "clientHeight":1600,"scale":1}}
        assert method=="Runtime.evaluate"
        read_count+=1
        width,height=(640,360) if change=="resize" and read_count==1 else (1920,1080)
        left=(2200-width)/2
        if change=="partial" and read_count==1:
            left+=50
        return {"result":{"value":{"source_width":width,"source_height":height,
            "left":left,"top":(1400-height)/2,"width":width,"height":height,
            "viewport_left":0,"viewport_top":0,"viewport_width":2200,
            "viewport_height":1400,"unoccluded":True,"fullscreen":False}}}
    monkeypatch.setattr(worker,"_rpc",rpc)
    call=worker.source_geometry(None,page,viewer,identity=("outer","loader"))
    if change in {"new_outer","new_viewer"}:
        with pytest.raises(ValueError):
            asyncio.run(call)
    else:
        source,anchor=asyncio.run(call)
        assert source==(1920,1080) and anchor==obs._tree(tree,worker._url_identity(page),viewer)
        assert read_count==(2 if change=="stable" else 3)


def test_functional_exercise_rejects_replaced_tree_before_input(monkeypatch):
    import time
    from clientflow_runtime import native_rdp_browser_exercise as exercise
    page="http://localhost:12345/qualification.html"
    viewer="http://localhost:12345/native-rdp/viewer.html"
    old=(("outer","loader",worker._url_identity(page)),"inner","old")
    new=(old[0],"inner","replacement")
    async def rpc(self,method,params=None):
        assert method=="Page.getFrameTree"
        return {}
    monkeypatch.setattr(exercise.Exercise,"rpc",rpc)
    monkeypatch.setattr(exercise,"_tree",lambda *_:new)
    async def run():
        with pytest.raises(ValueError):
            await exercise.exercise_native_functional(None,page_url=page,viewer_url=viewer,
                source=(1920,1080),seed="a"*64,physical_display=(1920,1080),
                deadline=time.monotonic()+10,expected_tree=old)
    asyncio.run(run())



def test_result_is_terminal_uplink_boundary_even_with_inflight_frame():
    async def run():
        entered=asyncio.Event()
        release=asyncio.Event()
        sent=[]
        class LocalWire:
            async def send(self,value):
                if value==b"before":
                    entered.set()
                    await release.wait()
                sent.append(value)
        local=worker.LocalBrowser(LocalWire(),{}, {})
        first=asyncio.create_task(local.forward_packet(b"before"))
        await entered.wait()
        result=asyncio.create_task(local.publish_result({"observed":True}))
        await asyncio.sleep(0)
        late=asyncio.create_task(local.forward_packet(b"late"))
        release.set()
        assert await first is True
        await result
        assert await late is False
        assert await local.forward_packet(b"another")==False
        assert sent==[b"before",{"type":"result","browser":{"observed":True}}]
        with pytest.raises(ValueError):
            await local.publish_result({})
        with pytest.raises(ValueError):
            await local.forward_packet("not-binary")
    asyncio.run(asyncio.wait_for(run(),timeout=5))


@pytest.mark.parametrize("complete", [False, True])
def test_local_relay_requires_ordered_stop_after_result(monkeypatch,complete):
    async def run():
        incoming=asyncio.Queue()
        browser_frames=asyncio.Queue()
        ready=asyncio.Event()
        sent=[]
        class LocalWire:
            async def send(self,value):sent.append(value)
            async def expect(self,kind,timeout):
                assert kind=="ready"
                ready.set()
                return {"type":"ready"}
            async def recv(self):return await incoming.get()
        class BrowserSocket:
            async def send(self,value):
                raise AssertionError("late relay data must not reach retired exercise")
            async def close(self,code):
                assert code==1011
            def __aiter__(self):return self
            async def __anext__(self):
                value=await browser_frames.get()
                if value is None:raise StopAsyncIteration
                return value
        monkeypatch.setattr(worker,"local_ticket",lambda *_:True)
        local=worker.LocalBrowser(LocalWire(),{"client_id":1,"session_id":SID}, {})
        local.sealed.set()
        task=asyncio.create_task(local.handle(BrowserSocket(),local.rdp_path))
        await ready.wait()
        if complete:
            await local.publish_result({"observed":True})
            await browser_frames.put(b"late")
            await asyncio.sleep(0)
            await incoming.put(b"in-flight")
        else:
            await browser_frames.put(None)
        if complete:
            await asyncio.sleep(0)
            assert not task.done()
            await incoming.put({"type":"stop"})
        await task
        assert local.stopped.is_set() is complete
        assert local.failed.is_set() is not complete
        assert sent==[{"type":"open"}]+([{"type":"result","browser":{"observed":True}}] if complete else [])
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_result_rejected_after_failed_browser():
    async def run():
        class LocalWire:
            async def send(self,value):raise AssertionError("failed browser cannot publish")
        local=worker.LocalBrowser(LocalWire(),{}, {})
        local.failed.set()
        with pytest.raises(ValueError):
            await local.publish_result({})
    asyncio.run(run())


def test_coordinated_request_fixed_origin_order_and_bounded_media(monkeypatch):
    from io import BytesIO
    from email.message import Message
    import json
    transport=SimpleNamespace(credential=SimpleNamespace(backend_url="https://display.example.invalid",client_id=3),
                              access_token=lambda:"secret-agent-token")
    ctx=SimpleNamespace(check_hostname=True)
    calls=[]
    class Response(BytesIO):
        status=200
        chunked=False
        headers=Message()
        headers["Content-Type"]="video/mp2t"
        headers["Content-Length"]="5"
    class Opener:
        def open(self,request,timeout):
            calls.append(request)
            assert request.full_url==f"https://display.example.invalid/api/remote-desktop-agent/clients/3/native-qualification/{SID}/coordinated"
            assert request.get_method()=="POST" and timeout==6
            assert request.get_header("Authorization")=="Bearer secret-agent-token"
            assert request.get_header("X-clientflow-request")==RID
            assert request.get_header("X-clientflow-qualification")=="C"*43
            assert request.get_header("Accept-encoding")=="identity"
            assert json.loads(request.data)==value
            return Response(b"media")
    monkeypatch.setattr(agent,"HTTPSHandler",lambda **kw:None)
    monkeypatch.setattr(agent,"build_opener",lambda *args:Opener())
    value={"operation":"media","viewer_id":"cf-viewer-v3-"+"a"*32+"-"+"a"*32,
           "name":"g-"+SID+"-segment-000000001.ts"}
    assert agent.coordinated_request(transport,ctx,order(),value)==(b"media","video/mp2t")
    for bad in (dict(value,name="../private"),dict(value,url="https://other.invalid"),
                dict(value,viewer_id="other"),{"operation":"arbitrary"}):
        with pytest.raises(ValueError):
            agent.coordinated_request(transport,ctx,order(),bad)
    assert len(calls)==1
    Response.headers.replace_header("Content-Length",str(8*1024*1024+1))
    with pytest.raises(ValueError):
        agent.coordinated_request(transport,ctx,order(),value)


def framed_coordinated_response(headers,body,status=200):
    """Use the real stdlib HTTP decoder, including chunk and EOF handling."""
    from http.client import HTTPResponse
    from io import BytesIO
    raw=(f"HTTP/1.1 {status} Fixture\r\n".encode("ascii")+
         b"".join(f"{key}: {value}\r\n".encode("ascii") for key,value in headers)+
         b"\r\n"+body)
    class Socket:
        def makefile(self,*args,**kwargs):
            return BytesIO(raw)
    response=HTTPResponse(Socket())
    response.begin()
    return response


@pytest.mark.parametrize("mime,body",[
    ("application/json",b'{"admitted":true}'),
    ("application/vnd.apple.mpegurl",b"#EXTM3U\n"),
    ("video/mp2t",b"fixture-media"),
    ("video/mp4",b"fixture-fragment"),
])
@pytest.mark.parametrize("framing",["content_length","chunked"])
def test_coordinated_response_accepts_exact_bounded_http_framing(mime,body,framing):
    headers=[("Content-Type",mime)]
    if framing=="content_length":
        headers.append(("Content-Length",str(len(body))))
        encoded=body
    else:
        headers.append(("Transfer-Encoding","chunked"))
        encoded=b"".join(f"{len(part):x}\r\n".encode("ascii")+part+b"\r\n"
                         for part in (body[:1],body[1:]))+b"0\r\n\r\n"
    with framed_coordinated_response(headers,encoded) as response:
        assert agent.read_coordinated_response(response,mime,len(body))==(body,mime,framing)


@pytest.mark.parametrize("headers,body,status,stage",[
    ([("Content-Length","3")],b"abc",403,"status"),
    ([("Content-Type","text/html"),("Content-Length","3")],b"abc",200,"duplicate_header"),
    ([("Content-Encoding","gzip"),("Content-Length","3")],b"abc",200,"content_encoding"),
    ([("Content-Length","3"),("Content-Length","3")],b"abc",200,"duplicate_header"),
    ([("Content-Length","3"),("Transfer-Encoding","chunked")],b"3\r\nabc\r\n0\r\n\r\n",200,"framing"),
    ([("Transfer-Encoding","gzip, chunked")],b"3\r\nabc\r\n0\r\n\r\n",200,"framing"),
    ([("Transfer-Encoding","chunked"),("Transfer-Encoding","chunked")],b"0\r\n\r\n",200,"duplicate_header"),
    ([],b"abc",200,"framing"),
    ([("Content-Length","-1")],b"abc",200,"framing"),
    ([("Content-Length","0")],b"",200,"size"),
    ([("Content-Length","4")],b"abcd",200,"size"),
    ([("Content-Length","3")],b"ab",200,"body_size"),
    ([("Transfer-Encoding","chunked")],b"0\r\n\r\n",200,"body_size"),
    ([("Transfer-Encoding","chunked")],b"4\r\nabcd\r\n0\r\n\r\n",200,"body_size"),
    ([("Transfer-Encoding","chunked")],b"3\r\nab",200,"body_read"),
    ([("Transfer-Encoding","chunked")],b"3\r\nabc\r\n",200,"body_read"),
])
def test_coordinated_response_rejects_ambiguous_or_incomplete_framing(headers,body,status,stage):
    with framed_coordinated_response([("Content-Type","application/json"),*headers],body,status) as response:
        with pytest.raises(agent.CoordinatedResponseRejected,match="^"+stage+"$"):
            agent.read_coordinated_response(response,"application/json",3)


def test_coordinated_response_rejects_wrong_mime():
    with framed_coordinated_response([("Content-Type","text/html"),("Content-Length","3")],b"abc") as response:
        with pytest.raises(agent.CoordinatedResponseRejected,match="^mime$"):
            agent.read_coordinated_response(response,"application/json",3)


@pytest.mark.parametrize("operation,body",[
    ("admit",b'{"admitted":1}'),
    ("admit",b'{"admitted":false}'),
    ("admit",b'{"admitted":true,"admitted":true}'),
    ("admit",b'{"closed":true}'),
    ("close",b'{"closed":true,"extra":null}'),
    ("close",b'{"closed":true} trailing'),
])
def test_coordinated_ack_is_exact_and_never_uses_truthiness(operation,body):
    with pytest.raises(agent.CoordinatedResponseRejected,match="^ack_schema$"):
        agent.validate_coordinated_ack(operation,body)


@pytest.mark.parametrize("operation,key",[("admit","admitted"),("close","closed")])
def test_coordinated_request_accepts_chunked_ack_and_logs_content_free_stage(monkeypatch,caplog,
                                                                              operation,key):
    import logging
    transport=SimpleNamespace(credential=SimpleNamespace(backend_url="https://display.example.invalid",client_id=3),
                              access_token=lambda:"private-agent-token")
    ctx=SimpleNamespace(check_hostname=True)
    body=('{"'+key+'":true}').encode("ascii")
    encoded=f"{len(body):x}\r\n".encode("ascii")+body+b"\r\n0\r\n\r\n"
    class Opener:
        def open(self,request,timeout):
            assert request.full_url==f"https://display.example.invalid/api/remote-desktop-agent/clients/3/native-qualification/{SID}/coordinated"
            assert request.get_method()=="POST" and timeout==6
            return framed_coordinated_response([("Content-Type","application/json"),
                                                ("Transfer-Encoding","chunked")],encoded)
    monkeypatch.setattr(agent,"HTTPSHandler",lambda **kw:None)
    monkeypatch.setattr(agent,"build_opener",lambda *args:Opener())
    monkeypatch.setattr(agent.logger,"propagate",True)
    with caplog.at_level(logging.INFO,logger=agent.logger.name):
        assert agent.coordinated_request(transport,ctx,order(),{"operation":operation})==(body,"application/json")
        encoded=b"7\r\nprivate"
        with pytest.raises(agent.CoordinatedResponseRejected,match="^body_read$"):
            agent.coordinated_request(transport,ctx,order(),{"operation":operation})
    assert f"operation={operation} outcome=complete framing=chunked" in caplog.text
    assert f"operation={operation} outcome=denied stage=body_read" in caplog.text
    assert all(value not in caplog.text for value in (SID,RID,"private","display.example.invalid"))
    assert str(agent.CoordinatedResponseRejected("private"))=="response"


def test_coordinated_media_wire_is_separate_from_rdp_frames():
    async def run():
        done=asyncio.Event()
        async def handler(reader,writer):
            w=wire.Wire(reader,writer)
            assert await w.recv()==b"rdp"
            assert await w.recv()==(b"M",b"media")
            assert await w.recv()=={"type":"ready"}
            await w.close()
            done.set()
        async with await asyncio.start_server(handler,"127.0.0.1",0) as server:
            reader,writer=await asyncio.open_connection("127.0.0.1",server.sockets[0].getsockname()[1])
            w=wire.Wire(reader,writer)
            await w.send(b"rdp")
            await w.send_media(b"media")
            await w.send({"type":"ready"})
            await done.wait()
            await w.close()
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_coordinated_adapter_requires_admission_and_correlates_chunked_responses():
    async def run():
        sent=asyncio.Queue()
        class LocalWire:
            async def send(self,value): await sent.put(value)
        local=worker.LocalBrowser(LocalWire(),{}, {})
        local.connected.set()
        identity="cf-viewer-v3-"+"a"*32+"-"+"a"*32
        media={"operation":"media","viewer_id":identity,"name":"g-"+SID+"-segment-000000001.ts"}
        with pytest.raises(ValueError):
            await local.coordinated(media)
        async def exchange(value,raw,mime,ident):
            pending=asyncio.create_task(local.coordinated(value))
            assert await sent.get()=={"type":"coordinated_request","id":ident,"value":value}
            with pytest.raises(ValueError):
                local.coordinated_reply({"type":"coordinated_response","id":ident+1,"size":len(raw),"mime":mime})
            local.coordinated_reply({"type":"coordinated_response","id":ident,"size":len(raw),"mime":mime})
            local.coordinated_reply((b"M",raw[:1]))
            if len(raw)>1:
                assert not pending.done()
                local.coordinated_reply((b"M",raw[1:]))
            return await pending
        assert await exchange({"operation":"admit"},b'{"admitted":true}',"application/json",1)
        assert local.coordinated_active
        assert await exchange(media,b"media","video/mp2t",2)==(b"media","video/mp2t")
        with pytest.raises(ValueError):
            await local.publish_result({})
        assert await exchange({"operation":"close"},b'{"closed":true}',"application/json",3)
        assert not local.coordinated_active and local.coordinated_pending is None
        await local.publish_result({"actual":True})
        assert await sent.get()=={"type":"result","browser":{"actual":True}}
    asyncio.run(asyncio.wait_for(run(),timeout=5))


@pytest.mark.parametrize("operation,key",[("admit","admitted"),("close","closed")])
def test_coordinated_worker_denies_numeric_ack_without_changing_lane_state(operation,key):
    async def run():
        sent=asyncio.Queue()
        class LocalWire:
            async def send(self,value): await sent.put(value)
        local=worker.LocalBrowser(LocalWire(),{}, {})
        local.connected.set()
        local.coordinated_active=operation=="close"
        pending=asyncio.create_task(local.coordinated({"operation":operation}))
        assert await sent.get()=={"type":"coordinated_request","id":1,"value":{"operation":operation}}
        raw=('{"'+key+'":1}').encode("ascii")
        local.coordinated_reply({"type":"coordinated_response","id":1,"size":len(raw),"mime":"application/json"})
        local.coordinated_reply((b"M",raw))
        with pytest.raises(ValueError):
            await pending
        assert local.coordinated_pending is None
        assert local.coordinated_active is (operation=="close")
        if operation=="close":
            with pytest.raises(ValueError):
                await local.publish_result({})
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_coordinated_media_operation_allowlist():
    root="cf-viewer-v3-"+"a"*32+"-"+"a"*32
    for name in ("index.m3u8","g-"+SID+"-segment-000000001.ts","g-"+SID+"-segment-000000002.m4s",
                 "g-"+SID+"-init.mp4"):
        value={"operation":"media","viewer_id":root,"name":name}
        assert wire.coordinated_value(value)==value
    for name in ("../index.m3u8","https://example.invalid/a.ts","g-"+SID+"-segment-000000001xts"):
        with pytest.raises(ValueError):
            wire.coordinated_value({"operation":"media","viewer_id":root,"name":name})
    with pytest.raises(ValueError):
        wire.coordinated_value({"operation":"leave","viewer_id":root,"source":"other"})


def test_coordinated_agent_bridge_keeps_media_off_rdp_relay(monkeypatch):
    async def run():
        incoming=asyncio.Queue()
        sent=[]
        chunks=[]
        relay=[]
        class Local:
            async def recv(self): return await incoming.get()
            async def send(self,value):
                sent.append(value)
                if isinstance(value,dict) and value.get("type")=="mapped":
                    await incoming.put({"type":"result","browser":{"actual":True}})
            async def send_media(self,raw):
                chunks.append(raw)
                await incoming.put(b"rdp")
                await incoming.put({"type":"begin"})
        class Peer:
            def __aiter__(self): return self
            async def __anext__(self): await asyncio.Future()
            async def send(self,value): relay.append(value)
        async def begin(*a,**k): return {"root":True}
        monkeypatch.setattr(agent,"begin_machine_native_rdp_input",begin)
        value={"operation":"admit"}
        await incoming.put({"type":"coordinated_request","id":1,"value":value})
        forward=asyncio.create_task(asyncio.sleep(100))
        try:
            mapped,browser=await agent.bridge(Local(),Peer(),forward,None,None,order(),
                coordinated=lambda actual:(b'{"admitted":true}',"application/json"))
            assert mapped=={"root":True} and browser=={"actual":True}
            assert chunks==[b'{"admitted":true}'] and relay==[b"rdp"]
            assert sent[0]=={"type":"coordinated_response","id":1,"size":17,"mime":"application/json"}
        finally:
            forward.cancel()
            await asyncio.gather(forward,return_exceptions=True)
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_coordinated_loopback_http_adapter_real_requests():
    import http.client
    import json
    import threading

    identity="cf-viewer-v3-"+"a"*32+"-"+"a"*32
    calls=[]
    def coordinated(value):
        calls.append(value)
        if value["operation"]=="heartbeat":
            return json.dumps({"viewer_id":identity,"generation_id":SID,
                               "generation_state":"running"}).encode("ascii"),"application/json"
        if value["operation"]=="leave":
            return json.dumps({"viewer_id":identity,"retired":True}).encode("ascii"),"application/json"
        return b"actual-media-bytes",wire.coordinated_mime(value)

    server=worker.page_server({"/qualification.html":b"<html></html>"},coordinated)
    server.ws_origin="ws://localhost:12345"
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    origin=f"http://localhost:{server.server_port}"
    host=f"localhost:{server.server_port}"

    def request(method,path,value=None,headers=None):
        connection=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=3)
        try:
            actual={"Host":host}
            if value is not None:
                actual.update({"Origin":origin,"Content-Type":"application/json"})
            actual.update(headers or {})
            body=json.dumps(value).encode("ascii") if value is not None else None
            connection.request(method,path,body=body,headers=actual)
            response=connection.getresponse()
            raw=response.read()
            return response.status,dict(response.getheaders()),raw
        finally:
            connection.close()

    heartbeat={"operation":"heartbeat","viewer_id":identity,"source":"desktop_visible:1"}
    media_path=f"/coordinated/media/{identity}/g-{SID}-segment-000000001.ts"
    try:
        status,headers,_=request("GET","/qualification.html")
        assert status==200 and "media-src 'self' blob:" in headers["Content-Security-Policy"]
        status,headers,raw=request("POST","/coordinated/viewer",heartbeat)
        assert status==200 and headers["Cache-Control"]=="no-store"
        assert json.loads(raw)["generation_id"]==SID
        status,headers,raw=request("GET",media_path)
        assert status==200 and headers["Content-Type"]=="video/mp2t" and raw==b"actual-media-bytes"
        assert calls==[heartbeat,{"operation":"media","viewer_id":identity,
                                  "name":f"g-{SID}-segment-000000001.ts"}]
        status,headers,raw=request("GET",f"/coordinated/media/{identity}/index.m3u8")
        assert status==200 and headers["Content-Type"]=="application/vnd.apple.mpegurl"
        assert headers["Cross-Origin-Resource-Policy"]=="same-origin" and raw==b"actual-media-bytes"
        assert calls[-1]=={"operation":"media","viewer_id":identity,"name":"index.m3u8"}
        for method,path,value,headers in (
            ("POST","/coordinated/viewer",heartbeat,{"Origin":"https://other.invalid"}),
            ("POST","/coordinated/viewer",heartbeat,{"Authorization":"Bearer forbidden"}),
            ("POST","/coordinated/viewer",heartbeat,{"Cookie":"forbidden=1"}),
            ("POST","/coordinated/viewer",{"operation":"admit"},{}),
            ("POST","/coordinated/viewer",{"operation":"close"},{}),
            ("GET",media_path+"?foreign=1",None,{}),
            ("GET",f"/coordinated/media/{identity}/../private",None,{}),
            ("GET",media_path,None,{"Host":"other.invalid"}),
            ("HEAD",media_path,None,{}),
        ):
            status,_,_=request(method,path,value,headers)
            assert status in {403,404,503}
        assert len(calls)==3
        leave={"operation":"leave","viewer_id":identity,"source":"desktop_absolute_timeout"}
        status,_,raw=request("POST","/coordinated/viewer",leave)
        assert status==200 and json.loads(raw)=={"viewer_id":identity,"retired":True}
        assert calls[-1]==leave
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
        assert not thread.is_alive()


@pytest.mark.parametrize("damage",["none","extra","missing","wrong_url","wrong_socket","same_id","foreign_id"])
def test_coordinated_target_pair_is_exactly_two_owned_pages(damage):
    rd_url="http://localhost:12345/qualification.html"
    ls_url="http://localhost:12345/coordinated-livestream.html"
    pages=[{"type":"page","id":"RD","url":rd_url,
            "webSocketDebuggerUrl":"ws://127.0.0.1:23456/devtools/page/RD"},
           {"type":"page","id":"LS","url":ls_url,
            "webSocketDebuggerUrl":"ws://127.0.0.1:23456/devtools/page/LS"}]
    rd_id,ls_id="RD","LS"
    if damage=="extra": pages.append(dict(pages[1],id="extra"))
    if damage=="missing": pages.pop()
    if damage=="wrong_url": pages[1]["url"]="http://localhost:12345/other"
    if damage=="wrong_socket": pages[1]["webSocketDebuggerUrl"]="ws://example.invalid:23456/devtools/page/LS"
    if damage=="same_id": ls_id=rd_id
    if damage=="foreign_id": pages[1]["id"]="foreign"
    if damage=="none":
        assert worker.coordinated_target_pair(pages,23456,rd_id,ls_id,rd_url,ls_url)==pages[1]["webSocketDebuggerUrl"]
    else:
        with pytest.raises(ValueError):
            worker.coordinated_target_pair(pages,23456,rd_id,ls_id,rd_url,ls_url)


def test_coordinated_playback_state_requires_exact_generation_and_identity():
    root="cf-viewer-v3-"+"a"*32+"-"+"a"*32
    value={"phase":"playing","id":root,"generation":SID}
    assert worker.coordinated_playing(value)==(root,SID)
    assert worker.coordinated_playing(value,root) is None
    assert worker.coordinated_playing(dict(value,phase="waiting")) is None
    assert worker.coordinated_root(root)=="a"*32
    for bad in (dict(value,generation="wrong"),dict(value,id="wrong"),dict(value,extra=True)):
        with pytest.raises(ValueError):
            worker.coordinated_playing(bad)


def test_agent_split_input_completion_keeps_independent_root_receipt(monkeypatch):
    async def run():
        incoming=asyncio.Queue()
        sent=[]
        root_actions=[]
        class Local:
            async def recv(self): return await incoming.get()
            async def send(self,value):
                sent.append(value)
                if value.get("type")=="mapped":
                    await incoming.put({"type":"qualification_complete"})
                elif value=={"type":"qualification_completed"}:
                    await incoming.put({"type":"result","browser":{"actual":True}})
        class Peer:
            def __aiter__(self): return self
            async def __anext__(self): await asyncio.Future()
        async def begin(*a,**k):
            root_actions.append("begin")
            return {"root":"mapped"}
        async def complete(*a,**k):
            assert k["session_id"]==SID and k["request_id"]==RID
            root_actions.append("complete")
            return {"root":"completed"}
        monkeypatch.setattr(agent,"begin_machine_native_rdp_input",begin)
        monkeypatch.setattr(agent,"complete_machine_native_rdp_input",complete)
        await incoming.put({"type":"begin"})
        forward=asyncio.create_task(asyncio.sleep(100))
        try:
            result=await agent.bridge(Local(),Peer(),forward,None,None,order(),separate_completion=True)
            assert result==({"root":"mapped"},{"actual":True},{"root":"completed"})
            assert root_actions==["begin","complete"]
            assert sent[-1]=={"type":"qualification_completed"}
        finally:
            forward.cancel()
            await asyncio.gather(forward,return_exceptions=True)
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_worker_split_input_completion_requires_mapped_root():
    async def run():
        class LocalWire:
            async def send(self,value):
                assert value=={"type":"qualification_complete"}
                local.input_completed.set()
        local=worker.LocalBrowser(LocalWire(),{}, {})
        with pytest.raises(ValueError):
            await local.complete_input()
        local.mapped.set_result(1)
        await local.complete_input()
        assert local.input_completion_requested and local.input_completed.is_set()
        with pytest.raises(ValueError):
            await local.complete_input()
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_split_input_completion_root_socket_uses_exact_newline_framing():
    import hashlib
    import json
    from clientflow_runtime import native_rdp_autologin as autologin
    seed="a"*64
    expected={"type":"qualification_complete","session_id":SID,"request_id":RID,"sequence":2}
    receipt={**expected,"type":"qualification_completed",
             "seed_sha256":hashlib.sha256(seed.encode("ascii")).hexdigest()}
    class Writer:
        def get_extra_info(self,name):
            assert name=="socket"
            return self
        def getsockopt(self,*args):
            import struct
            return struct.pack("3i",1,0,0)
        def write(self,raw):
            assert raw.endswith(b"\n") and raw.count(b"\n")==1
            assert json.loads(raw)==expected
        async def drain(self): pass
    class Reader:
        async def readline(self):
            return json.dumps(receipt).encode("ascii")+b"\n"
    assert asyncio.run(autologin.complete_machine_native_rdp_input(Reader(),Writer(),
        session_id=SID,request_id=RID,seed=seed))==receipt


def test_coordinated_browser_admission_reserves_retirement_time():
    threshold=worker.COORDINATED_BROWSER_SECONDS+worker.COORDINATED_RETIRE_RESERVE
    assert worker.coordinated_budget(1000,1000-threshold)
    assert not worker.coordinated_budget(1000,1000-threshold+0.001)
    assert not worker.coordinated_budget(1000,1001)


def test_split_agent_rejects_media_before_independent_input_completion():
    async def run():
        class Local:
            async def recv(self):
                return {"type":"coordinated_request","id":1,"value":{"operation":"admit"}}
        class Peer:
            def __aiter__(self): return self
            async def __anext__(self): await asyncio.Future()
        calls=[]
        forward=asyncio.create_task(asyncio.sleep(100))
        try:
            with pytest.raises(ValueError):
                await agent.bridge(Local(),Peer(),forward,None,None,order(),
                    coordinated=lambda value:calls.append(value),separate_completion=True)
            assert not calls
        finally:
            forward.cancel()
            await asyncio.gather(forward,return_exceptions=True)
    asyncio.run(asyncio.wait_for(run(),timeout=5))


def test_coordinated_browser_diagnostics_are_fixed_content_free_and_bounded():
    observed={"phase":"waiting","visible":True,"isolated":True,"video":True,
              "h264":False,"media_error":4,"ready_state":0,"has_generation":False,
              "url":"private","generation":"private","viewer":"private"}
    assert worker.coordinated_diagnostic(observed)=={
        "phase":"waiting","visible":True,"isolated":True,"video":True,
        "h264":False,"media_error":4,"ready_state":0,"has_generation":False}
    assert worker.coordinated_diagnostic({"phase":"private","media_error":99,
        "ready_state":True,"visible":"private"})==worker.coordinated_diagnostic(None)


@pytest.mark.parametrize("damage",["none","non_ci","mismatch","relative","not_executable","directory","missing"])
def test_coordinated_ci_uses_same_executable_launcher_as_js_without_host_ownership_policy(
        monkeypatch,tmp_path,damage):
    from scripts import prove_clientflow_native_rdp_browser_start as fixture
    executable=tmp_path/"runner-wrapper"
    executable.write_text("#!/bin/sh\nexit 0\n",encoding="ascii")
    executable.chmod(0o755)
    launcher=tmp_path/"google-chrome"
    launcher.symlink_to(executable)
    monkeypatch.setenv("GITHUB_ACTIONS","true")
    monkeypatch.setenv("CHROME_PATH",str(launcher))
    monkeypatch.setattr(fixture.shutil,"which",lambda name:str(launcher) if name=="google-chrome" else None)
    if damage=="non_ci":
        monkeypatch.setenv("GITHUB_ACTIONS","false")
    elif damage=="mismatch":
        monkeypatch.setenv("CHROME_PATH",str(executable))
    elif damage=="relative":
        monkeypatch.setenv("CHROME_PATH","google-chrome")
    elif damage=="not_executable":
        executable.chmod(0o644)
    elif damage=="directory":
        executable.unlink()
        executable.mkdir()
    elif damage=="missing":
        executable.unlink()
    if damage=="none":
        # The launcher is intentionally preserved, not its resolved target.
        assert fixture.ci_media_browser()==launcher
    else:
        with pytest.raises(RuntimeError):
            fixture.ci_media_browser()

@pytest.mark.parametrize("change", ["stable","resized","delayed","placeholder","replaced","expired","partial"])
def test_mapping_reanchors_only_before_first_proof_on_same_tree(monkeypatch, capsys, change):
    """Regression: two stable pre-map samples can precede a negotiated resize."""
    import time
    from clientflow_runtime import native_rdp_browser_observation as obs
    page="http://localhost:12345/qualification.html"
    viewer="http://localhost:12345/native-rdp/viewer.html"
    outer={"id":"outer","loaderId":"loader","url":page}
    inner={"id":"inner","loaderId":"child","parentId":"outer","url":viewer}
    tree={"frameTree":{"frame":outer,"childFrames":[{"frame":inner}]}}
    mapped=False
    calls=0
    mapped_reads=0
    async def rpc(_socket,ident,method,params=None):
        nonlocal calls,mapped_reads
        calls+=1
        if method=="Page.getFrameTree":
            if mapped and change=="replaced":
                return {"frameTree":{"frame":outer,"childFrames":[
                    {"frame":dict(inner,loaderId="replacement")}]}}
            return tree
        if method=="Page.createIsolatedWorld":
            return {"executionContextId":1}
        if method=="Page.getLayoutMetrics":
            return {"cssVisualViewport":{"pageX":0,"pageY":0,"clientWidth":2400,
                    "clientHeight":1600,"scale":1}}
        assert method=="Runtime.evaluate"
        if mapped:
            mapped_reads+=1
        width,height=(1920,1080) if mapped and change in {"resized","partial","delayed"} else (1024,768)
        if mapped and (change=="placeholder" or (change=="delayed" and mapped_reads<=3)):
            width,height=300,150
        return {"result":{"value":{"source_width":width,"source_height":height,
            "left":(2200-width)/2+(50 if mapped and change=="partial" else 0),
            "top":(1400-height)/2,"width":width,"height":height,
            "viewport_left":0,"viewport_top":0,"viewport_width":2200,
            "viewport_height":1400,"unoccluded":True,"fullscreen":False}}}
    monkeypatch.setattr(worker,"_rpc",rpc)
    async def run():
        nonlocal mapped
        pre,anchor=await worker.source_geometry(None,page,viewer,identity=("outer","loader"))
        assert pre==(1024,768) and anchor==obs._tree(tree,worker._url_identity(page),viewer)
        mapped=True
        before=calls
        deadline=time.monotonic()+(.6 if change in {"partial","placeholder"} else 2)
        if change=="expired":
            deadline=time.monotonic()-1
        physical=(1920,1080) if change in {"resized","partial","delayed","placeholder"} else pre
        args=dict(identity=("outer","loader"),tree=anchor,initial_source=pre,
                  physical_display=physical,deadline=deadline)
        if change in {"replaced","expired","partial","placeholder"}:
            with pytest.raises((ValueError,RuntimeError,asyncio.TimeoutError)):
                await worker.mapped_source_geometry(None,page,viewer,**args)
            if change=="expired":
                assert calls==before
            return
        final=await worker.mapped_source_geometry(None,page,viewer,**args)
        assert final==physical
        if change=="delayed":
            assert mapped_reads==5  # three rejected placeholders, two exact samples
        # The old source contract still rejects a changed framebuffer during
        # presentation/input: only the pre-proof binding was moved.
        if change=="resized":
            response=await rpc(None,0,"Runtime.evaluate")
            metrics=await rpc(None,1,"Page.getLayoutMetrics")
            with pytest.raises(ValueError):
                obs._clip(response["result"]["value"],metrics,pre)
            assert obs._clip(response["result"]["value"],metrics,final)["width"]==1920
    asyncio.run(run())
    out=capsys.readouterr().err
    if change in {"stable","resized","delayed"}:
        assert "CLIENTFLOW_NATIVE_RDP_MAPPED_GEOMETRY=1024x768->" in out
    else:
        assert "CLIENTFLOW_NATIVE_RDP_MAPPED_GEOMETRY=" not in out


def test_short_tab_switch_bounds_round_outward_and_require_both_visibility_acknowledgements():
    assert worker.short_hidden_bounds_ms(0,0,27,27)=={"minimum":27000,"maximum":27000}
    assert worker.short_hidden_bounds_ms(0,.1002,27.2007,27.2992)=={
        "minimum":27100,"maximum":27300}
    for stamps in (
        (0,1,27,28), # outer duration alone never proves 27 seconds hidden
        (0,1,28,30), # upper bound reaches actual cutoff
        (0,2,1,28), (0,0,29,28), (-1,0,27,28),
        (0,0,float("inf"),float("inf")), (0,False,27,28),
    ):
        with pytest.raises(ValueError):
            worker.short_hidden_bounds_ms(*stamps)
