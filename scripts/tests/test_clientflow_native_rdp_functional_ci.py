"""Host-free tests of the CI diagnostic harness, not functional RDP evidence."""
import asyncio
from contextlib import redirect_stdout
import io
import json
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pathlib import Path
import sys
import tempfile
import subprocess
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prove_clientflow_native_rdp_functional_ci as ci


class DiagnosticHarnessTests(unittest.TestCase):
    def test_decoded_peer_trace_correlates_before_and_after_without_guessing(self):
        prefix = b"CF_PEER_STATUS=CONTEXT_BOUND\nCF_PEER_STATUS=BOUND\n"
        def event(scope, seq, move, button, down, region="center"):
            return (f"CF_PEER_EVENT scope={scope} seq={seq} monotonic_ms=100 move={move} "
                    f"primary={button} down={down} wheel=0 region={region}\n").encode()
        d1 = event("decoded",1,1,0,0,"right")
        f1 = event("forwarded",1,1,0,0,"right")
        d2 = event("decoded",2,1,0,0)
        d3 = event("decoded",3,0,1,1)
        f3 = event("forwarded",3,0,1,1)
        raw = prefix + d1 + f1 + d2 + d3 + f3
        report = ci.peer_trace_summary(raw)
        self.assertTrue(report["valid"])
        self.assertEqual((report["decoded"], report["forwarded"]),(3,2))
        self.assertEqual([e["seq"] for e in report["events"] if e["scope"]=="forwarded"],[1,3])
        self.assertTrue(report["events"][2]["move"])
        self.assertEqual(report["events"][2]["region"],"center")
        for bad in (raw + b"SECRET_INPUT\n", prefix + d1 + d2 + f1,
                    prefix + d1 + f1 + f1, raw + b"CF_PEER_STATUS=OVERFLOW\n",
                    raw + b"CF_PEER_STATUS=ADDITIONAL_PEER\n", d1 + f1, prefix, prefix+d1):
            with self.subTest(bad=bad):
                clean = ci.peer_trace_summary(bad)
                self.assertFalse(clean["valid"])
                self.assertNotIn("SECRET_INPUT",json.dumps(clean))
        with tempfile.TemporaryFile() as stream:
            stream.write(raw); stream.flush()
            offset = stream.tell()
            self.assertTrue(ci.read_peer_trace(stream)["valid"])
            self.assertEqual(stream.tell(),offset)
            stream.write(b"x" * (ci.PEER_TRACE_LIMIT+1)); stream.flush()
            self.assertFalse(ci.read_peer_trace(stream)["valid"])

    def test_decoded_peer_hooks_forward_original_arguments_and_results(self):
        source = (Path(ci.__file__).resolve().parent / "native_rdp_peer_trace.c").read_text()
        self.assertIn('return original_forwarded(subsystem, client, flags, x, y);',source)
        self.assertIn('BOOL result = original_decoded(input, flags, x, y);',source)
        self.assertIn('peer->context->input->MouseEvent = decoded;',source)
        self.assertIn('subsystem->MouseEvent = forwarded;',source)
        self.assertIn('dlsym(RTLD_NEXT, "freerdp_peer_context_new_ex")',source)
        self.assertIn('sequence = prior;',source)
        for forbidden in ('KeyboardEvent', 'XTestFake', 'PTR_FLAGS_MOVE;', 'pointerX =', 'pointerY ='):
            self.assertNotIn(forbidden,source)

    def test_arm_approach_only_varies_one_guarded_unpressed_move(self):
        async def run(mode, reject_extra=False):
            calls = []
            wire = types.SimpleNamespace(out_bytes=1, in_bytes=1)
            trace = ci.InputTrace(arm_approach=mode)
            class Driver:
                geometry = (10,20,800,400)
                def point(self, geometry, target):
                    x,y,w,h = geometry
                    return (x+w*target[0], y+h*target[1])
                def step(self, phase):
                    self.phase = phase
                async def rpc(self, method, params=None):
                    calls.append((method, dict(params or {})))
                    return {"ok": True}
                async def mouse(self, kind, point, **kw):
                    calls.append(("guard", self.phase, kind, point, dict(kw)))
                    if reject_extra and len(calls) == 1:
                        raise ValueError("original geometry guard rejected")
                    return await self.rpc("Input.dispatchMouseEvent",
                        {"type":kind, "x":point[0], "y":point[1], **kw})
            old_mouse, old_rpc, old_step = Driver.mouse, Driver.rpc, Driver.step
            driver=Driver()
            center=driver.point(driver.geometry,ci.ARM)
            right=driver.point(driver.geometry,ci.RIGHT)
            async def original(_socket, **_kwargs):
                driver.step("input_pointer_arm")
                await driver.mouse("mouseMoved", center)
                await driver.mouse("mousePressed", center, buttons=1, button="left", clickCount=1)
                await driver.mouse("mouseReleased", center, button="left", clickCount=1)
                driver.step("input_pointer")
                await driver.mouse("mouseMoved", right)
                return "unchanged"
            with redirect_stdout(io.StringIO()) as output:
                args=dict(original=original,exercise_class=Driver,wire=wire,page_url="p",viewer_url="v")
                if reject_extra:
                    with self.assertRaisesRegex(ValueError,"original geometry guard rejected"):
                        await trace.exercise(None,**args)
                else:
                    self.assertEqual(await trace.exercise(None,**args),"unchanged")
            self.assertIs(Driver.rpc,old_rpc)
            self.assertIs(Driver.step,old_step)
            self.assertIs(Driver.mouse,old_mouse)
            expected=[("guard","input_pointer_arm","mouseMoved",center,{})]
            if mode != "original":
                extra = right if mode == "displaced" else center
                expected.insert(0,("guard","input_pointer_arm","mouseMoved",extra,{}))
            expected.extend([("guard","input_pointer_arm","mousePressed",center,
                              {"buttons":1,"button":"left","clickCount":1}),
                             ("guard","input_pointer_arm","mouseReleased",center,
                              {"button":"left","clickCount":1}),
                             ("guard","input_pointer","mouseMoved",right,{})])
            self.assertEqual([x for x in calls if x[0]=="guard"],expected[:1] if reject_extra else expected)
            if reject_extra:
                self.assertEqual(len(calls),1)
            else:
                self.assertEqual(len(calls),2*len(expected))
            report=json.loads(output.getvalue().split("=",1)[1])
            self.assertEqual(report["arm_approach"],mode)
            self.assertEqual(report["arm_approach_count"],0 if mode=="original" else 1)
            self.assertEqual(report["arm_hold_count"],0)
        for mode in ci.ARM_APPROACHES:
            with self.subTest(mode=mode):
                asyncio.run(run(mode))
        asyncio.run(run("displaced",reject_extra=True))
        with self.assertRaisesRegex(RuntimeError,"invalid_arm_approach"):
            ci.InputTrace(arm_approach="unexpected")
        with self.assertRaisesRegex(RuntimeError,"confounded_arm_variation"):
            ci.InputTrace(arm_approach="displaced",arm_click_mode="held")

    def test_initial_click_hold_varies_only_one_original_press(self):
        async def run(mode):
            calls = []
            wire = types.SimpleNamespace(out_bytes=1, in_bytes=1)
            trace = ci.InputTrace(arm_click_mode=mode)
            class Driver:
                def step(self, phase):
                    self.phase = phase
                async def rpc(self, method, params=None):
                    calls.append((method, dict(params or {})))
                    return {"ok": True}
            old_step, old_rpc = Driver.step, Driver.rpc
            press = {"type":"mousePressed","button":"left","buttons":1,"clickCount":1,"x":10,"y":20}
            release = {"type":"mouseReleased","button":"left","buttons":0,"clickCount":1,"x":10,"y":20}
            async def original(_socket, **_kwargs):
                driver = Driver()
                for phase in ("input_pointer_arm", "input_click"):
                    driver.step(phase)
                    self.assertEqual(await driver.rpc("Input.dispatchMouseEvent", press), {"ok":True})
                    await driver.rpc("Page.getFrameTree")
                    await driver.rpc("Input.dispatchMouseEvent", release)
                return "unchanged"
            async def sleep(seconds):
                calls.append(("hold", seconds))
            with redirect_stdout(io.StringIO()) as output, patch.object(ci.asyncio, "sleep", sleep):
                self.assertEqual(await trace.exercise(None, original=original,
                    exercise_class=Driver, wire=wire, page_url="page", viewer_url="viewer"), "unchanged")
            self.assertIs(Driver.rpc,old_rpc)
            self.assertIs(Driver.step,old_step)
            expected = [("Input.dispatchMouseEvent", press)]
            if mode == "held":
                expected.append(("hold", ci.ARM_HOLD_SECONDS))
            expected.extend([("Page.getFrameTree", {}), ("Input.dispatchMouseEvent", release),
                             ("Input.dispatchMouseEvent", press), ("Page.getFrameTree", {}),
                             ("Input.dispatchMouseEvent", release)])
            self.assertEqual(calls,expected)
            self.assertEqual(trace.arm_hold_count, 1 if mode == "held" else 0)
            report=json.loads(output.getvalue().split("=",1)[1])
            self.assertEqual(report["arm_click_mode"],mode)
            self.assertEqual(report["arm_hold_count"],trace.arm_hold_count)
            times=[x["monotonic_ms"] for x in report["samples"]]
            self.assertEqual(times, sorted(times))
        for mode in ci.ARM_CLICK_MODES:
            with self.subTest(mode=mode):
                asyncio.run(run(mode))
        with self.assertRaisesRegex(RuntimeError, "invalid_arm_click_mode"):
            ci.InputTrace(arm_click_mode="unexpected")

    def test_native_capture_source_does_not_consume_or_inject_events(self):
        # The CI run compiles and executes the native implementation against
        # actual GTK. This local guard checks only the diagnostic constraints.
        source = (Path(ci.__file__).resolve().parent / "native_rdp_gdk_trace.c").read_text()
        self.assertIn("return FALSE; /* Never consume or claim the event. */", source)
        self.assertIn("GTK_PHASE_CAPTURE", source)
        self.assertIn("install_capture(GTK_WIDGET(window), &window_scope)", source)
        self.assertIn("install_capture(area, &area_scope)", source)
        self.assertIn("gtk_widget_pick(", source)
        self.assertIn("gtk_widget_compute_point(", source)
        self.assertIn("area_region=%s picked=%s", source)
        self.assertNotIn("%f",source)
        for forbidden in ("return TRUE", "gtk_widget_grab_focus", "gtk_window_present",
                          "g_signal_emit", "gdk_event_put", "gtk_gesture_set_state"):
            self.assertNotIn(forbidden, source)

    def test_target_sampler_ab_preserves_exercise_results_and_cleanup(self):
        async def run(mode, should_fail):
            trace = types.SimpleNamespace(x11_samples=[])
            started = asyncio.Event()
            stopped = asyncio.Event()
            calls = []
            wire, socket, env, result = object(), object(), {}, object()
            async def sampler(actual_env, actual_trace, actual_wire):
                self.assertIs(actual_env, env)
                self.assertIs(actual_trace, trace)
                self.assertIs(actual_wire, wire)
                started.set()
                trace.x11_samples.append({"diagnostic": True})
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            async def exercise(actual_socket, **kwargs):
                calls.append((actual_socket, kwargs))
                if mode == "enabled":
                    await asyncio.wait_for(started.wait(), 1)
                if should_fail:
                    raise ValueError("unchanged exercise failure")
                return result
            trace.exercise = exercise
            with patch.object(ci, "sample_x11_pointer", sampler), redirect_stdout(io.StringIO()) as output:
                args = dict(target_sampler=mode, env=env, trace=trace, wire=wire, original="fixture")
                if should_fail:
                    with self.assertRaisesRegex(ValueError, "unchanged exercise failure"):
                        await ci.exercise_with_target_sampler(socket, **args)
                else:
                    self.assertIs(await ci.exercise_with_target_sampler(socket, **args), result)
            self.assertEqual(calls, [(socket, {"wire": wire, "original": "fixture"})])
            self.assertEqual(started.is_set(), mode == "enabled")
            self.assertEqual(stopped.is_set(), mode == "enabled")
            exported = json.loads(output.getvalue().split("=", 1)[1])
            self.assertEqual(exported, [{"diagnostic": True}] if mode == "enabled" else [])
        for mode in ("enabled", "disabled"):
            for should_fail in (True, False):
                with self.subTest(mode=mode, should_fail=should_fail):
                    asyncio.run(run(mode, should_fail))

    def test_invalid_target_sampler_mode_fails_closed(self):
        async def run():
            with self.assertRaisesRegex(RuntimeError, "invalid_target_sampler_mode"):
                await ci.exercise_with_target_sampler(None, target_sampler="unknown",
                                                     env={}, trace=None, wire=None)
        asyncio.run(run())

    def test_browser_event_trace_exports_only_allowlisted_observations(self):
        value = {"events":[{"kind":"mousedown", "canvas":True, "center":True,
                            "button":0, "buttons":1, "raw":"DO_NOT_EXPORT"},
                           {"kind":"keydown", "key":"DO_NOT_EXPORT"},
                           {"kind":[], "button":0},
                           {"kind":"mouseup", "canvas":"DO_NOT_EXPORT", "button":99}],
                 "dropped":2, "canvas_focused":False, "password":"DO_NOT_EXPORT"}
        clean = ci.filter_input_trace(value)
        self.assertEqual(clean, {"events":[{"kind":"mousedown", "canvas":True,
                                          "center":True, "button":0, "buttons":1},
                                         {"kind":"mouseup"}], "dropped":2, "canvas_focused":False})
        self.assertIsNone(ci.filter_input_trace({"events":None}))
        self.assertEqual(len(ci.filter_input_trace({"events":[{"kind":"focus"}]*100})["events"]),96)
        self.assertNotIn("DO_NOT_EXPORT",json.dumps(clean))

    def test_passive_inner_frame_capture_never_dispatches_or_focuses(self):
        script = r'''const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const canvas={getBoundingClientRect:()=>({left:10,top:20,width:200,height:100}),
  focus(){throw Error('must not focus')},dispatchEvent(){throw Error('must not dispatch')}};
const listeners=new Map(),doc={querySelector:()=>canvas,querySelectorAll:()=>[canvas],
  activeElement:canvas,hasFocus:()=>true,addEventListener:(name,fn,opts)=>{
    assert.equal(opts.passive,true);assert.equal(opts.capture,true);listeners.set(name,fn);
  }};
const context=vm.createContext({document:doc});
assert.equal(vm.runInContext(fs.readFileSync(0,'utf8'),context),true);
assert.equal(listeners.size,10);
assert.equal(listeners.has('keydown'),false);
const e={type:'mousedown',clientX:110,clientY:70,isTrusted:true,target:canvas,button:0,buttons:1,
  preventDefault(){throw Error('must not suppress')},stopPropagation(){throw Error('must not suppress')}};
for(let i=0;i<100;i++)listeners.get('mousedown')(e);
const r=vm.runInContext('globalThis.__cfCiInputTrace()',context);
assert.equal(r.events.length,96);assert.equal(r.dropped,4);assert.equal(r.events[0].center,true);
assert.equal(r.events[0].canvas,true);assert.equal(r.events[0].trusted,true);
assert.equal(Object.hasOwn(r.events[0],'clientX'),false);'''
        result = subprocess.run(["node","-e",script], input=ci.INPUT_TRACE_INSTALL, text=True,
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_cdp_trace_anchors_frame_and_preserves_original_exercise_error(self):
        async def run():
            tree=(("outer","loader","test"),"inner","loader")
            calls=[]
            async def rpc(_socket, _ident, method, params=None):
                calls.append((method,params))
                if method=="Page.getFrameTree": return {}
                if method=="Page.createIsolatedWorld":
                    self.assertEqual(params["frameId"],"inner")
                    return {"executionContextId":7}
                if method=="Runtime.evaluate":
                    value=True if params["expression"]==ci.INPUT_TRACE_INSTALL else {"events":[{"kind":"mousedown","trusted":True}]}
                    return {"result":{"value":value}}
                raise AssertionError(method)
            trace=ci.InputTrace()
            wire=types.SimpleNamespace(out_bytes=10,in_bytes=20)
            class Driver:
                def step(self,phase): self.phase=phase
                async def rpc(self,method,params=None):
                    wire.out_bytes+=4
                    return {"ok":True}
            old_step,old_rpc=Driver.step,Driver.rpc
            async def original(_socket,**_kwargs):
                driver=Driver()
                driver.step("input_pointer_arm")
                self.assertEqual(await driver.rpc("Input.dispatchMouseEvent",{"type":"mousePressed","x":10}),{"ok":True})
                driver.step("input_pointer_armed_pixels")
                raise ValueError("original marker mismatch")
            output=io.StringIO()
            with patch.object(ci.worker,"_rpc",rpc,create=True),patch.object(ci.worker,"_tree",lambda *_:tree,create=True),patch.object(ci.worker,"_url_identity",lambda x:x,create=True):
                await trace.install(None,"page","viewer",tree)
                with redirect_stdout(output):
                    with self.assertRaisesRegex(ValueError,"original marker mismatch"):
                        await trace.exercise(None,original=original,exercise_class=Driver,wire=wire,page_url="page",viewer_url="viewer")
            self.assertIs(Driver.step,old_step)
            self.assertIs(Driver.rpc,old_rpc)
            result=json.loads(output.getvalue().split("=",1)[1])
            self.assertEqual(result["observer"],"installed")
            self.assertEqual(result["browser"]["events"],[{"kind":"mousedown","trusted":True}])
            self.assertEqual([v["kind"] for v in result["samples"]],
                ["exercise_started","phase_start","mousePressed_sent","mousePressed_ack","phase_start","exercise_ended"])
            self.assertEqual(result["samples"][2]["relay_to_peer"],10)
            self.assertEqual(result["samples"][3]["relay_to_peer"],14)
            self.assertTrue(all("x" not in v for v in result["samples"]))
            self.assertTrue(all(method in ("Page.getFrameTree","Page.createIsolatedWorld","Runtime.evaluate") for method,_ in calls))
        asyncio.run(run())

    def test_x11_trace_only_counts_known_pointer_event_names(self):
        raw=b"EVENT type 15 (RawButtonPress)\n  detail: 1\n  secret: DO_NOT_EXPORT\nEVENT type 16 (RawButtonRelease)\nEVENT type 13 (RawKeyPress)\nEVENT type 9 (FocusIn)\n"
        result=ci.x11_input_summary(raw)
        self.assertEqual(result["RawButtonPress"],1)
        self.assertEqual(result["RawButtonRelease"],1)
        self.assertEqual(result["FocusIn"],1)
        self.assertNotIn("RawKeyPress",result)
        self.assertNotIn("DO_NOT_EXPORT",json.dumps(result))

    def test_x11_target_trace_distinguishes_frame_center_and_focus(self):
        calls=[]
        replies={
            ("xdotool","search","--onlyvisible","--name","^ClientFlow input qualification$"):"123\n",
            ("xwininfo","-id","123","-tree"):"Parent window id: 0x7c\n  0x7d child DO_NOT_EXPORT\n",
            ("xwininfo","-id","123"):
                "Absolute upper-left X: 0\n Absolute upper-left Y: 0\n Width: 2560\n Height: 1080\n",
            ("xdotool","getmouselocation","--shell"):"X=1280\nY=540\nSCREEN=0\nWINDOW=124\n",
            ("xdotool","getwindowfocus"):"125\n", ("xdotool","getactivewindow"):"123\n"}
        def query(*args):
            calls.append(args)
            return replies[args]
        result=ci.x11_pointer_target(query)
        self.assertEqual(result,{"fixture_identified":True,"focus_is_fixture":True,
            "active_is_fixture":True,"pointer_is_fixture":False,"pointer_is_fixture_frame":True,
            "pointer_inside_fixture":True,"pointer_center":True})
        self.assertNotIn("DO_NOT_EXPORT",json.dumps(result))
        replies[("xdotool","getmouselocation","--shell")]="X=1\nY=1\nWINDOW=77\n"
        result=ci.x11_pointer_target(query)
        self.assertFalse(result["pointer_center"])
        self.assertFalse(result["pointer_is_fixture"])
        self.assertFalse(result["pointer_is_fixture_frame"])
        self.assertEqual(ci.x11_pointer_target(lambda *_:None),{"fixture_identified":False})

    def test_only_disposable_browser_window_receives_vertical_reserve(self):
        args = ["chrome", "--headless=new", "--window-size=2880,1440", "about:blank"]
        self.assertEqual(ci.ci_window_args(args),
                         ["chrome", "--headless=new", "--window-size=2880,1504", "about:blank"])
        self.assertEqual(ci.SIZE, (2560, 1080))
        self.assertEqual(args[2], "--window-size=2880,1440")
        for invalid in (args[:2], args + ["--window-size=100,100"],
                        ["chrome", "--window-size=2880,1441"]):
            with self.assertRaisesRegex(RuntimeError, "ci_window_size_binding"):
                ci.ci_window_args(invalid)

    def test_certificate_must_be_complete_unique_and_parseable(self):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ci-only")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(1)
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(minutes=1)).sign(key, hashes.SHA256()))
        pem = cert.public_bytes(serialization.Encoding.PEM)
        expected = cert.fingerprint(hashes.SHA256()).hex()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shadow.crt"
            self.assertIsNone(ci.certificate_fingerprint(path))
            for broken in (pem[:len(pem)//2], pem + pem, b"not a certificate"):
                path.write_bytes(broken)
                self.assertIsNone(ci.certificate_fingerprint(path))
            for valid in (pem, pem + b"\nPublic certificate description\n"):
                path.write_bytes(valid)
                self.assertEqual(ci.certificate_fingerprint(path), expected)

    def test_geometry_diagnostic_preserves_failure_and_redacts_values(self):
        async def run():
            calls = []
            async def rpc(_socket, _ident, method, params=None):
                calls.append(method)
                if method == "Page.createIsolatedWorld":
                    return {"executionContextId": 7}
                if method == "Runtime.evaluate":
                    if params.get("expression") == ci.READY_DIAGNOSTIC_EXPRESSION:
                        return {"result": {"value": {"status_class": "viewer_failed", "canvas": True,
                            "source_width": 300, "secret": "NO_EXPORT", "status_hidden": False}}}
                    return {"result": {"value": None}}
                raise AssertionError(method)
            def clip(*_a, **_kw):
                raise AssertionError("must not run")
            async def original(ws, _page, _viewer, *, identity):
                self.assertEqual(identity, ("fixed",))
                await ci.worker._rpc(ws, 1, "Page.createIsolatedWorld", {})
                await ci.worker._rpc(ws, 2, "Runtime.evaluate", {"expression": "existing"})
                raise RuntimeError("original readiness failure")
            output = io.StringIO()
            with patch.object(ci.worker, "_rpc", rpc, create=True), patch.object(ci.worker, "_clip", clip, create=True):
                with redirect_stdout(output):
                    with self.assertRaisesRegex(RuntimeError, "original readiness failure"):
                        await ci.source_geometry_diagnostic(None, "page", "viewer", identity=("fixed",), original=original)
                self.assertIs(ci.worker._rpc, rpc)
                self.assertIs(ci.worker._clip, clip)
            report = json.loads(output.getvalue().split("=", 1)[1])
            self.assertFalse(report["ready"])
            self.assertEqual(report["dom_null"], 1)
            self.assertEqual(report["clip_attempts"], 0)
            self.assertEqual(report["post_failure_dom"], {"canvas": True, "source_width": 300,
                "status_class": "viewer_failed", "status_hidden": False})
            self.assertNotIn("NO_EXPORT", output.getvalue())
            self.assertEqual(calls, ["Page.createIsolatedWorld", "Runtime.evaluate", "Runtime.evaluate"])
        asyncio.run(run())

    def test_geometry_diagnostic_preserves_success_and_clip_rejection(self):
        async def run(should_fail):
            expected = object()
            calls = []
            async def rpc(*_a, **_kw):
                raise AssertionError("no additional RPC on clip-only path")
            def clip(value, metrics, source, **kwargs):
                calls.append((value, metrics, source))
                kwargs["diagnostic"]("scale")
                if should_fail:
                    raise ValueError("original clip error")
                return expected
            async def original(_ws, _page, _viewer, *, identity):
                return ci.worker._clip({"viewport_width": 100, "viewport_height": 100}, {}, (100, 100))
            output = io.StringIO()
            with patch.object(ci.worker, "_rpc", rpc, create=True), patch.object(ci.worker, "_clip", clip, create=True):
                with redirect_stdout(output):
                    if should_fail:
                        with self.assertRaisesRegex(ValueError, "original clip error"):
                            await ci.source_geometry_diagnostic(None, "page", "viewer", identity=(), original=original)
                    else:
                        self.assertIs(await ci.source_geometry_diagnostic(None, "page", "viewer", identity=(), original=original), expected)
            report = json.loads(output.getvalue().split("=", 1)[1])
            self.assertEqual(report["ready"], not should_fail)
            self.assertEqual(report["last_clip_phase"], "scale")
            self.assertEqual(report["clip_attempts"], 1)
            self.assertEqual(report["clip_successes"], 0 if should_fail else 1)
            self.assertEqual(len(calls), 1)
        asyncio.run(run(True))
        asyncio.run(run(False))

    def test_shadow_summary_never_prints_unstructured_log_content(self):
        raw = b"[ERROR] TLS certificate ERRCONNECT_TLS_CONNECT_FAILED user=DO_NOT_EXPORT\n[INFO] CONNECTION_STATE_ACTIVE graphics\n"
        report = ci.shadow_log_summary(raw)
        self.assertEqual(report["levels"]["ERROR"], 1)
        self.assertEqual(report["classes"]["tls_certificate"], 1)
        self.assertEqual(report["error_codes"], ["ERRCONNECT_TLS_CONNECT_FAILED"])
        self.assertEqual(report["states"], ["CONNECTION_STATE_ACTIVE"])
        self.assertNotIn("DO_NOT_EXPORT", json.dumps(report))

    def test_platform_adapter_preserves_actual_input_challenge_and_source(self):
        source = ci.ROOT / "client/runtime/clientflow_runtime"
        original = (source / "native_rdp_input_surface.py").read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            path = ci.prepare_surface(Path(directory))
            copied = path.read_text()
            self.assertIn('def _wayland_display(): return "ci-x11-unused"', copied)
            self.assertIn('print("CI_GTK_CALLBACK", action.__name__', copied)
            self.assertIn('if not ready or not focused_surface()', copied)
            self.assertIn('gdk_capture.clientflow_ci_attach_capture() != 1', copied)
            self.assertIn('native-rdp-gdk-trace.so', copied)
            self.assertIn('advanced = action(*args)', copied)
            self.assertIn('if code==0 and ready and completed:', copied)
            self.assertEqual((path.parent / "native_rdp_input_challenge.py").read_bytes(),
                             (source / "native_rdp_input_challenge.py").read_bytes())
            compile(copied, str(path), "exec")
        self.assertEqual((source / "native_rdp_input_surface.py").read_bytes(), original)

    def test_unadmitted_wire_cannot_produce_a_receipt(self):
        async def run():
            with patch.object(ci, "root_sealer", return_value=None):
                wire = ci.FunctionalWire({}, None, "a" * 64, None, {})
            for message, error in (({"type": "open"}, "test_open_order"),
                                   ({"type": "begin"}, "test_begin_order"),
                                   ({"type": "qualification_complete"}, "test_completion_order"),
                                   ({"type": "result", "browser": {}}, "test_result_order"),
                                   ({"type": "browser_closed"}, "test_closed_order")):
                with self.assertRaisesRegex(RuntimeError, error):
                    await wire.send(message)
            self.assertFalse(wire.completed or wire.browser_closed or wire.mapped)
            self.assertIsNone(wire.result)
            await wire.close()
        asyncio.run(run())

    def test_private_socket_roundtrip_and_unsolicited_completion_denied(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                sock = Path(directory) / "fixture.sock"
                closed = asyncio.Event()

                async def echo(reader, writer):
                    try:
                        message = await reader.readexactly(4)
                        writer.write(message[::-1])
                        await writer.drain()
                        await reader.read()
                    finally:
                        writer.close()
                        await writer.wait_closed()
                        closed.set()

                server = await asyncio.start_unix_server(echo, str(sock))
                with patch.object(ci, "root_sealer", return_value=None):
                    wire = ci.FunctionalWire({}, sock, "a" * 64, None, {})
                async with server:
                    try:
                        with self.assertRaisesRegex(RuntimeError, "test_open_order"):
                            await wire.send({"type": "open"})
                        wire.envelope = {}
                        await wire.send({"type": "open"})
                        self.assertEqual(await wire.expect("ready"), {"type": "ready"})
                        await wire.send(b"test")
                        self.assertEqual(await asyncio.wait_for(wire.recv(), 3), b"tset")
                        self.assertEqual((wire.in_bytes, wire.out_bytes), (4, 4))
                        with self.assertRaisesRegex(RuntimeError, "test_completion_order"):
                            await wire.send({"type": "qualification_complete"})
                        with self.assertRaisesRegex(RuntimeError, "test_result_order"):
                            await wire.send({"type": "result", "browser": {}})
                        with self.assertRaisesRegex(RuntimeError, "test_closed_order"):
                            await wire.send({"type": "browser_closed"})
                        self.assertFalse(wire.completed or wire.browser_closed)
                        self.assertIsNone(wire.result)
                    finally:
                        await wire.close()
                        await asyncio.wait_for(closed.wait(), 3)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
