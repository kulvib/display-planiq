"""Bounded browser exercise for an already authorized, dedicated RDP job.

No admission, credentials, network discovery, arbitrary input, page navigation,
viewport emulation or human-session attachment. The future machine coordinator
must own the disposable browser, session and client GTK challenge lifecycle.
Browser observations alone do not authorize a release PASS.
"""
import asyncio
import json
import math
import time

from .browser_document import _rpc, _url_identity
from .browser_pixels import require
from .native_rdp_browser_observation import (_observe_native_surface, _tree, _clip,
                                            EXPRESSION, OBSERVATION_PHASES)
from .native_rdp_input_challenge import markers, pointer_arm_marker, pointer_position_markers, PHASES, LEFT, RIGHT, ARM, FUNCTIONAL_SECONDS
from .remote_desktop_visual_pattern import valid_marker

STEP_SECONDS = 4
TOTAL_SECONDS = 28
# Fixed, bounded path; keep all existing observation and exercise deadlines.
# I471 observed a ~375 ms physical arrival, not a decoded protocol cause.
POINTER_PATH_STEPS = 16
POINTER_PATH_INTERVAL = .025
POINTER_ENTRY = (.875, .125)
# I471 observed continuous in-zone physical motion, and I474 observed no
# unsolicited events after its 250 ms settle. These are engineering inputs,
# not a proven explanation of the I472 loss or physical acceptance.
POINTER_TARGET_OFFSETS = (-.020, .020, -.015, .015, -.010, .010, -.005, 0)
POINTER_SETTLE_SECONDS = .250

EXERCISE_PHASES = frozenset(["initial","presentation_initial_fit","presentation_resolution_initial","presentation_native_control","presentation_native_pixels","presentation_native_state","presentation_zoom_control","presentation_zoom_pixels","presentation_zoom_state","presentation_fit_control","presentation_fit_pixels","presentation_fit_state","presentation_fullscreen_control","presentation_fullscreen_pixels","presentation_fullscreen_resolution","presentation_exit_fullscreen_control","presentation_exit_fullscreen_pixels","presentation_final_resolution","input_initial_pixels","input_focus_handoff","input_pointer_preposition","input_pointer_preposition_pixels","input_pointer_center","input_pointer_center_pixels","input_pointer_arm","input_pointer_armed_pixels","input_pointer","input_pointer_pixels","input_click","input_click_pixels","input_drag","input_drag_pixels","input_scroll","input_scroll_pixels","input_keyboard","input_keyboard_pixels","final_anchor"])

# Fixed selectors within the uniquely identified production viewer panel.
# No caller-controlled selector, JavaScript, destination or input.
CONTROLS = {
    "fit": 'button[title="Tilpas uden opskalering"]',
    "native": 'button[title="Original pixelstørrelse (1:1)"]',
    "zoom_out": 'button[aria-label="Zoom ud"]',
    "fullscreen": 'button[aria-label="Fuldskærm"]',
    "exit_fullscreen": 'button[aria-label="Afslut fuldskærm"]',
}
CONTROL_EXPRESSION = """(() => {
  const panels=document.querySelectorAll('[data-clientflow-native-rdp-panel]');
  const frames=document.querySelectorAll('iframe[title="ClientFlow Remote Desktop"]');
  if(panels.length!==1||frames.length!==1||!panels[0].contains(frames[0])||
     document.visibilityState!=='visible')return null;
  const items=panels[0].querySelectorAll(SELECTOR);
  if(items.length!==1)return null;
  const e=items[0],r=e.getBoundingClientRect(),s=getComputedStyle(e);
  if(r.width<=0||r.height<=0||s.visibility!=='visible'||s.display==='none'||
     e.disabled||e.getAttribute('aria-disabled')==='true')return null;
  const x=r.left+r.width/2,y=r.top+r.height/2;
  const hit=document.elementFromPoint(x,y);
  if(!hit||!e.contains(hit))return null;
  return {x,y,pressed:e.getAttribute('aria-pressed'),label:e.getAttribute('aria-label'),
    text:e.innerText?.trim()||'',value:e.value??null};
})()"""


# Fixed isolated-world expressions on the already anchored viewer only.
# These hand focus to a disposable machine browser; never dispatch a click,
# bring a background tab to the foreground or inspect credentials.
OUTER_FOCUS = "document.hasFocus() && document.visibilityState==='visible'"
FOCUS_HANDOFF = """(() => {
  const c=document.querySelector('#viewport > canvas#canvas');
  if(!c||document.querySelectorAll('#canvas').length!==1||
     document.visibilityState!=='visible')return false;
  window.focus();
  c.focus({preventScroll:true});
  return document.hasFocus() && document.activeElement===c;
})()"""
FOCUS_READ = """(() => {
  const c=document.querySelector('#viewport > canvas#canvas');
  return !!c && document.querySelectorAll('#canvas').length===1 &&
    document.visibilityState==='visible' && document.hasFocus() &&
    document.activeElement===c;
})()"""



class Exercise:
    def __init__(self, socket, *, page_url, viewer_url, source):
        self.socket = socket
        self.page_url = page_url
        self.viewer_url = viewer_url
        self.source = source
        self.outer = _url_identity(page_url)
        self.inner = _url_identity(viewer_url)
        require(self.outer[:3] == self.inner[:3]
                and self.inner[3:] == ("/native-rdp/viewer.html", "", ""))
        require(isinstance(source, tuple) and len(source) == 2
                and all(type(n) is int and 16 <= n <= 8192 for n in source)
                and source[0]*source[1] <= 32*1024*1024)
        self.tree = None
        self.geometry = None
        self._input_focus_context = None
        self.ident = 1000
        self.phase = "initial"
        self.observation_phase = "not_started"

    def step(self, phase):
        require(phase in EXERCISE_PHASES)
        self.phase = phase
        self.observation_phase = "not_started"

    def observe_phase(self, phase):
        require(phase in OBSERVATION_PHASES)
        self.observation_phase = phase

    async def rpc(self, method, params=None):
        self.ident += 1
        return await asyncio.wait_for(
            _rpc(self.socket, self.ident, method, params), timeout=2)

    async def anchor(self):
        tree = _tree(await self.rpc("Page.getFrameTree"), self.outer, self.viewer_url)
        require(self.tree is None or self.tree == tree)
        self.tree = tree
        return tree

    async def see(self, marker, *, mode="fit", zoom=100, fullscreen=False,
                  pointer_marker=None, stable_pointer=False):
        require(not stable_pointer or (pointer_marker is not None and self.geometry is not None))
        deadline = time.monotonic() + STEP_SECONDS
        last_rejection = None
        matched = 0
        while time.monotonic() < deadline:
            self.observe_phase("frame_anchor")
            await self.anchor()
            try:
                result, geometry, tree = await asyncio.wait_for(
                    _observe_native_surface(self.socket, page_url=self.page_url,
                        viewer_url=self.viewer_url, marker=marker, source=self.source,
                        mode=mode, zoom=zoom, expected_fullscreen=fullscreen,
                        expected_tree=self.tree, diagnostic=self.observe_phase,
                        **({"pointer_marker":pointer_marker} if pointer_marker is not None else {})), timeout=2)
            except ValueError:
                matched = 0
                last_rejection = self.observation_phase
                # A new frame may still be in transit. A changed document,
                # failed RPC timeout or missing frame-tree identity never retries.
                await self.anchor()
                await asyncio.sleep(.1)
                continue
            require(tree == self.tree)
            if stable_pointer:
                # Two successive exact seed-bound observations at the same
                # anchored geometry. A mismatch breaks the sequence. No new
                # dispatch or deadline is created by a rejected capture.
                require(geometry == self.geometry)
                if time.monotonic() >= deadline:
                    break
                matched += 1
                if matched < 2:
                    last_rejection = None
                    await asyncio.sleep(.1)
                    continue
            return result, geometry
        if last_rejection is not None:
            self.observe_phase(last_rejection)
        raise ValueError("Expected distinct browser compositor observation missing")

    async def guard_input_surface(self):
        tree = await self.anchor()
        world = await self.rpc("Page.createIsolatedWorld", {
            "frameId":tree[0][0], "worldName":"clientflow-rdp-input-guard"})
        context = world.get("executionContextId")
        require(type(context) is int and context > 0)
        reply = await self.rpc("Runtime.evaluate", {"expression":EXPRESSION,
            "contextId":context,"returnByValue":True,"silent":True,"awaitPromise":False})
        require("exceptionDetails" not in reply)
        current = reply.get("result",{}).get("value")
        _clip(current, await self.rpc("Page.getLayoutMetrics"), self.source,
              expected_fullscreen=False)
        require(current == self.geometry)
        await self.anchor()

    async def focus_value(self, context, expression):
        reply = await self.rpc("Runtime.evaluate", {"expression":expression,
            "contextId":context,"returnByValue":True,"silent":True,"awaitPromise":False})
        require("exceptionDetails" not in reply
                and reply.get("result",{}).get("value") is True)

    async def handoff_input_focus(self):
        # The initial seed-bound image and its geometry have already passed.
        # Fail closed if either document, surface or focus is unavailable.
        await self.guard_input_surface()
        tree = await self.anchor()
        self.observe_phase("input_focus_outer")
        world = await self.rpc("Page.createIsolatedWorld", {
            "frameId":tree[0][0],"worldName":"clientflow-rdp-input-focus"})
        outer = world.get("executionContextId")
        require(type(outer) is int and outer > 0)
        await self.focus_value(outer, OUTER_FOCUS)
        self.observe_phase("input_focus_inner")
        world = await self.rpc("Page.createIsolatedWorld", {
            "frameId":tree[1],"worldName":"clientflow-rdp-input-focus"})
        inner = world.get("executionContextId")
        require(type(inner) is int and inner > 0 and inner != outer)
        await self.anchor()
        await self.focus_value(inner, FOCUS_HANDOFF)
        await self.guard_input_surface()
        await self.focus_value(inner, FOCUS_READ)
        self._input_focus_context = inner

    async def dispatch(self, method, **params):
        await self.guard_input_surface()
        # The input exercise must establish this context before any gesture.
        # The standalone focus diagnostic also uses mouse() to test its
        # presentation-only first-click behavior without this handoff.
        if self._input_focus_context is not None:
            self.observe_phase("input_focus_inner")
            await self.focus_value(self._input_focus_context, FOCUS_READ)
        await self.rpc(method, params)

    async def mouse(self, kind, point, *, buttons=0, button="none", **extra):
        await self.dispatch("Input.dispatchMouseEvent", type=kind, x=point[0],
                            y=point[1], buttons=buttons, button=button, **extra)

    async def move_path(self, start, end, *, buttons=0, button="none"):
        # A CDP acknowledgement is not evidence that the remote GTK handler
        # received motion. Use distinct interior points at a bounded cadence
        # rather than two nearly simultaneous absolute displacements.
        # Each event retains the original document and geometry guard.
        require(start != end)
        for index in range(1, POINTER_PATH_STEPS + 1):
            fraction = index / POINTER_PATH_STEPS
            target = end if index == POINTER_PATH_STEPS else tuple(
                a + (b-a)*fraction for a,b in zip(start,end))
            await asyncio.sleep(POINTER_PATH_INTERVAL)
            await self.mouse("mouseMoved", self.point(self.geometry,target),
                             buttons=buttons, button=button)

    async def settle_pointer_target(self, target):
        # Distinct unpressed moves strictly inside the existing target zone.
        # Finish exactly at the original target before verifying its pixels.
        require(target in (RIGHT, ARM))
        x, y = target
        for offset in POINTER_TARGET_OFFSETS:
            await asyncio.sleep(POINTER_PATH_INTERVAL)
            await self.mouse("mouseMoved", self.point(self.geometry,(x+offset,y)))
        await asyncio.sleep(POINTER_SETTLE_SECONDS)

    @staticmethod
    def point(geometry, normalized):
        x, y = normalized
        require(0 < x < 1 and 0 < y < 1)
        result = (geometry["left"]+geometry["width"]*x,
                  geometry["top"]+geometry["height"]*y)
        require(all(type(v) in (float,int) and math.isfinite(v) and 0 <= v <= 16384
                    for v in result))
        return result

    async def control(self, kind):
        selectors = {**CONTROLS, "resolution": '[aria-label^="Skærmopløsning "]',
                     "zoom_value": 'select[aria-label="Zoomniveau"]'}
        require(kind in selectors)
        tree = await self.anchor()
        world = await self.rpc("Page.createIsolatedWorld", {
            "frameId":tree[0][0], "worldName":"clientflow-rdp-control-guard"})
        context = world.get("executionContextId")
        require(type(context) is int and context > 0)
        expression = CONTROL_EXPRESSION.replace("SELECTOR", json.dumps(selectors[kind]))
        reply = await self.rpc("Runtime.evaluate", {"expression":expression,
            "contextId":context,"returnByValue":True,"silent":True,"awaitPromise":False})
        require("exceptionDetails" not in reply)
        result = reply.get("result",{}).get("value")
        require(isinstance(result,dict)
                and set(result)=={"x","y","pressed","label","text","value"}
                and all(type(result[k]) in (int,float) and math.isfinite(result[k])
                        and 0<=result[k]<=16384 for k in ("x","y")))
        await self.anchor()
        return result

    async def click_control(self, kind):
        require(kind in CONTROLS)
        first = await self.control(kind)
        point = {"x":first["x"], "y":first["y"]}
        await self.rpc("Input.dispatchMouseEvent", {"type":"mouseMoved",**point})
        # A hover or layout change must not redirect a click.
        second = await self.control(kind)
        require(first == second)
        await self.rpc("Input.dispatchMouseEvent", {"type":"mousePressed",**point,
            "button":"left","buttons":1,"clickCount":1})
        await self.anchor()
        await self.rpc("Input.dispatchMouseEvent", {"type":"mouseReleased",**point,
            "button":"left","buttons":0,"clickCount":1})

    async def presentation(self, marker, physical_display):
        require(valid_marker(marker) and isinstance(physical_display,tuple)
                and len(physical_display)==2
                and all(type(n) is int and 16<=n<=8192 for n in physical_display))
        width,height = physical_display

        async def resolution():
            value = await self.control("resolution")
            require(value["label"] == f"Skærmopløsning {width} gange {height}"
                    and value["text"] == f"{width} × {height}")

        self.step("presentation_initial_fit")
        await self.see(marker)
        self.step("presentation_resolution_initial")
        await resolution()
        self.step("presentation_native_control")
        await self.click_control("native")
        self.step("presentation_native_pixels")
        await self.see(marker,mode="native")
        self.step("presentation_native_state")
        require((await self.control("native"))["pressed"]=="true")
        self.step("presentation_zoom_control")
        await self.click_control("zoom_out")
        self.step("presentation_zoom_pixels")
        await self.see(marker,mode="zoom",zoom=75)
        self.step("presentation_zoom_state")
        require((await self.control("zoom_value"))["value"]=="75")
        self.step("presentation_fit_control")
        await self.click_control("fit")
        self.step("presentation_fit_pixels")
        await self.see(marker)
        self.step("presentation_fit_state")
        require((await self.control("fit"))["pressed"]=="true")
        self.step("presentation_fullscreen_control")
        await self.click_control("fullscreen")
        self.step("presentation_fullscreen_pixels")
        await self.see(marker,fullscreen=True)
        self.step("presentation_fullscreen_resolution")
        await resolution()
        self.step("presentation_exit_fullscreen_control")
        await self.click_control("exit_fullscreen")
        self.step("presentation_exit_fullscreen_pixels")
        await self.see(marker)
        self.step("presentation_final_resolution")
        await resolution()
        return {"source_width":self.source[0],"source_height":self.source[1],
            "confirmed_display_width":width,"confirmed_display_height":height,
            "actual_compositor_challenge_match":True,"native_1_to_1_observed":True,
            "zoom_percent_observed":75,"fit_observed":True,
            "fullscreen_enter_exit_observed":True}

    async def input(self, seed):
        codes = markers(seed)
        self.step("input_initial_pixels")
        position_codes = pointer_position_markers(seed)
        _, geometry = await self.see(codes[0], pointer_marker=position_codes["idle"])
        self.geometry = geometry
        self.step("input_focus_handoff")
        await self.handoff_input_focus()
        require(self._input_focus_context is not None)
        left = self.point(geometry, LEFT)
        middle = self.point(geometry, ARM)
        right = self.point(geometry, RIGHT)

        async def next_marker(index):
            _, current = await self.see(codes[index])
            # No input into a resized, moved or replaced canvas. Do not
            # recalculate a later gesture on an unreviewed surface.
            require(current == geometry)

        # CDP acknowledgements do not establish native pointer delivery. The
        # I436 decoded traces proved that a center move can be suppressed.
        # Use a noncentral arrival and independently match each auxiliary
        # position marker together with the unchanged original initial code
        # in one real compositor image. No click until both are observed at
        # the same geometry; no extra click, retry, or extended deadline.
        self.step("input_pointer_preposition")
        # Enter the canvas at a distinct, already hit-tested neutral location
        # before the rightward arrival. A pointer entering a surface may only
        # establish crossing state; the right checkpoint needs actual motion.
        # All dispatches retain the same frame and geometry guard. Neither
        # the entry event nor CDP acknowledgement counts as pixel evidence.
        await self.mouse("mouseMoved", self.point(geometry, POINTER_ENTRY))
        await self.move_path(POINTER_ENTRY, RIGHT)
        await self.settle_pointer_target(RIGHT)
        self.step("input_pointer_preposition_pixels")
        _, current = await self.see(codes[0], pointer_marker=position_codes["right"],
                                    stable_pointer=True)
        require(current == geometry)
        self.step("input_pointer_center")
        await self.move_path(RIGHT, ARM)
        await self.settle_pointer_target(ARM)
        self.step("input_pointer_center_pixels")
        _, current = await self.see(codes[0], pointer_marker=position_codes["center"],
                                    stable_pointer=True)
        require(current == geometry)
        # The original neutral click, armed checkpoint, actual pointer
        # movement and remaining five gesture/marker proofs stay intact.
        self.step("input_pointer_arm")
        await self.mouse("mousePressed", middle, buttons=1, button="left", clickCount=1)
        await self.mouse("mouseReleased", middle, button="left", clickCount=1)
        self.step("input_pointer_armed_pixels")
        _, current = await self.see(pointer_arm_marker(seed))
        require(current == geometry)
        self.step("input_pointer")
        await self.move_path(ARM, LEFT)
        self.step("input_pointer_pixels")
        await next_marker(1)
        self.step("input_click")
        await self.mouse("mousePressed", left, buttons=1, button="left", clickCount=1)
        await self.mouse("mouseReleased", left, button="left", clickCount=1)
        self.step("input_click_pixels")
        await next_marker(2)
        self.step("input_drag")
        await self.mouse("mousePressed", left, buttons=1, button="left", clickCount=1)
        await self.move_path(LEFT, ARM, buttons=1, button="left")
        await asyncio.sleep(.15)
        await self.move_path(ARM, RIGHT, buttons=1, button="left")
        await self.mouse("mouseReleased", right, button="left", clickCount=1)
        self.step("input_drag_pixels")
        await next_marker(3)
        self.step("input_scroll")
        await self.mouse("mouseWheel", right, deltaX=0, deltaY=120)
        self.step("input_scroll_pixels")
        await next_marker(4)
        self.step("input_keyboard")
        await self.dispatch("Input.dispatchKeyEvent", type="keyDown", key=" ", code="Space",
                            windowsVirtualKeyCode=32, nativeVirtualKeyCode=32)
        await self.dispatch("Input.dispatchKeyEvent", type="keyUp", key=" ", code="Space",
                            windowsVirtualKeyCode=32, nativeVirtualKeyCode=32)
        self.step("input_keyboard_pixels")
        await next_marker(5)
        return {"source_width":self.source[0], "source_height":self.source[1],
                "actual_compositor_challenge_match":True,
                "input_phases_observed":list(PHASES[:-1]),
                "challenge_markers_observed":len(codes)}


async def exercise_native_input(socket, *, page_url, viewer_url, source, seed):
    """Observe six distinct seed-bound frames around five fixed gestures.

    The caller must terminate its isolated browser/session on any failure;
    do not send cleanup input to a changed document or a human session.
    """
    driver = Exercise(socket, page_url=page_url, viewer_url=viewer_url, source=source)
    return await asyncio.wait_for(driver.input(seed), timeout=TOTAL_SECONDS)


async def exercise_native_presentation(socket, *, page_url, viewer_url, source,
                                       marker, physical_display):
    """Use actual fixed UI controls, same source and independently bound monitor.

    The dedicated browser must be large enough for a completely visible 1:1
    image. A partial/off-screen image cannot satisfy this observation.
    """
    driver = Exercise(socket,page_url=page_url,viewer_url=viewer_url,source=source)
    return await asyncio.wait_for(driver.presentation(marker,physical_display),
                                  timeout=TOTAL_SECONDS)



async def exercise_native_functional(socket, *, page_url, viewer_url, source, seed,
                                     physical_display, deadline, diagnostic=None, expected_tree=None):
    """Observe presentation and input on one anchored, disposable document.

    The caller sets its monotonic deadline *before* requesting the physical
    GTK surface. The first challenge marker is stable until the first input;
    the terminal marker is deliberately short-lived. Presentation must
    therefore precede input, restore fit/fullscreen state, and never acquire
    a second document anchor. This is browser evidence, not release authority.
    """
    require(type(deadline) in (float, int) and math.isfinite(deadline))
    remaining = min(FUNCTIONAL_SECONDS, deadline - time.monotonic())
    require(remaining > 0)
    codes = markers(seed)
    driver = Exercise(socket, page_url=page_url, viewer_url=viewer_url, source=source)
    if expected_tree is not None:
        driver.tree = expected_tree

    async def run():
        presentation = await driver.presentation(codes[0], physical_display)
        inputs = await driver.input(seed)
        driver.step("final_anchor")
        await driver.anchor()
        return {"presentation": presentation, "input": inputs}

    try:
        return await asyncio.wait_for(run(), timeout=remaining)
    except (Exception, asyncio.CancelledError):
        if diagnostic is not None:
            diagnostic(driver.phase, driver.observation_phase)
        raise
