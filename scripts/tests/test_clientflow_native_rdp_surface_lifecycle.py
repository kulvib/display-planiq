"""Host-free regression of root-only actual child receipt handling."""
from pathlib import Path
import socket
import sys
import types
import uuid

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"client/runtime"))
from clientflow_runtime import remote_desktop_capture as capture
from clientflow_runtime import server


def request(action):
    return {"action":"qualification_native_input_"+action,
            "session_id":str(uuid.uuid4()),"request_id":str(uuid.uuid4()),"seed":"a"*64}


def test_only_root_peer_can_invoke_machine_surface_action():
    req=request("start")
    class Peer:
        def __init__(self,uid): self.uid=uid
        def getsockopt(self,*args):
            import struct
            assert args==(socket.SOL_SOCKET,socket.SO_PEERCRED,12)
            return struct.pack("3i",1,self.uid,1)
    server.require_action_peer(Peer(0),req,capture.NATIVE_INPUT_ACTIONS)
    with pytest.raises(server.RpcError):
        server.require_action_peer(Peer(123),req,capture.NATIVE_INPUT_ACTIONS)
    server.require_action_peer(Peer(123),{"action":"shout"},capture.NATIVE_INPUT_ACTIONS)


@pytest.mark.parametrize("case",["success","wrong_receipt","exit_failed","foreign","busy"])
def test_machine_surface_only_completes_from_exact_owned_child(monkeypatch,case):
    import io
    calls=[]
    class Process:
        def __init__(self):
            self.stdout=io.BytesIO(b"")
            self.running=True
        def poll(self):
            return None if self.running else 0
        def wait(self,timeout=None):
            self.running=False
            return 1 if case=="exit_failed" else 0
        def communicate(self,timeout=None):
            return (b"wrong" if case=="wrong_receipt" else b"CLIENTFLOW_RDP_INPUT_COMPLETED_V1\n",None)
    process=Process()
    monkeypatch.setattr(capture,"_trusted_executable",lambda *a,**k:"python")
    monkeypatch.setattr(capture,"_trusted_worker",lambda *a:"fixed-helper")
    monkeypatch.setattr(capture,"_SHOUT",types.SimpleNamespace(process=None))
    def spawn(argv,**kwargs):
        assert argv[:3]==["python","-B","fixed-helper"]
        assert kwargs["env"]=={"fixed":"environment"}
        calls.append("spawn")
        return process
    monkeypatch.setattr(capture.subprocess,"Popen",spawn)
    monkeypatch.setattr(capture,"_await_shout_ready",lambda proc,**kw:
        calls.append("mapped") if proc is process and kw["expected"]==b"CLIENTFLOW_RDP_INPUT_MAPPED_V1\n"
        else pytest.fail("Wrong child or readiness"))
    monkeypatch.setattr(capture,"_stop_shout",lambda proc:calls.append("stop"))
    surface=capture._NativeInputSurface()
    req=request("start")
    identity=surface.binding(req)
    assert surface.handle(req,{"fixed":"environment"})=={**identity,"state":"mapped"}
    finish={**req,"action":"qualification_native_input_finish"}
    if case=="success":
        assert surface.handle(finish,{})=={**identity,"state":"completed"}
    elif case=="foreign":
        with pytest.raises(RuntimeError):
            surface.handle({**finish,"session_id":str(uuid.uuid4())},{})
        assert surface.process is process
        surface.handle({**req,"action":"qualification_native_input_abort"},{})
    elif case=="busy":
        with pytest.raises(RuntimeError):
            surface.handle(request("start"),{})
        assert surface.process is process
        surface.handle({**req,"action":"qualification_native_input_abort"},{})
    else:
        with pytest.raises(RuntimeError):
            surface.handle(finish,{})
    assert surface.process is None and surface.identity is None
    assert calls==["spawn","mapped","stop"]
