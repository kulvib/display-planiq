"""Bounded browser exercise for an already authorized, dedicated RDP job.

No admission, credentials, network discovery, arbitrary input, page navigation,
viewport emulation or human-session attachment. The future machine coordinator
must own the disposable browser, session and client GTK challenge lifecycle.
Browser observations alone do not authorize a release PASS.
"""
import asyncio
import math
import time

from .browser_document import _rpc, _url_identity
from .browser_pixels import require
from .native_rdp_browser_observation import _observe_native_surface, _tree, _clip, EXPRESSION
from .native_rdp_input_challenge import markers, PHASES, LEFT, RIGHT

STEP_SECONDS = 4
TOTAL_SECONDS = 28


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
        self.ident = 1000

    async def rpc(self, method, params=None):
        self.ident += 1
        return await asyncio.wait_for(
            _rpc(self.socket, self.ident, method, params), timeout=2)

    async def anchor(self):
        tree = _tree(await self.rpc("Page.getFrameTree"), self.outer, self.viewer_url)
        require(self.tree is None or self.tree == tree)
        self.tree = tree
        return tree

    async def see(self, marker, *, mode="fit", zoom=100, fullscreen=False):
        deadline = time.monotonic() + STEP_SECONDS
        while time.monotonic() < deadline:
            await self.anchor()
            try:
                result, geometry, tree = await asyncio.wait_for(
                    _observe_native_surface(self.socket, page_url=self.page_url,
                        viewer_url=self.viewer_url, marker=marker, source=self.source,
                        mode=mode, zoom=zoom, expected_fullscreen=fullscreen,
                        expected_tree=self.tree), timeout=2)
            except ValueError:
                # A new frame may still be in transit. A changed document,
                # failed RPC timeout or missing frame-tree identity never retries.
                await self.anchor()
                await asyncio.sleep(.1)
                continue
            require(tree == self.tree)
            return result, geometry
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

    async def dispatch(self, method, **params):
        await self.guard_input_surface()
        await self.rpc(method, params)

    async def mouse(self, kind, point, *, buttons=0, button="none", **extra):
        await self.dispatch("Input.dispatchMouseEvent", type=kind, x=point[0],
                            y=point[1], buttons=buttons, button=button, **extra)

    @staticmethod
    def point(geometry, normalized):
        x, y = normalized
        require(0 < x < 1 and 0 < y < 1)
        result = (geometry["left"]+geometry["width"]*x,
                  geometry["top"]+geometry["height"]*y)
        require(all(type(v) in (float,int) and math.isfinite(v) and 0 <= v <= 16384
                    for v in result))
        return result

    async def input(self, seed):
        codes = markers(seed)
        _, geometry = await self.see(codes[0])
        self.geometry = geometry
        left = self.point(geometry, LEFT)
        middle = self.point(geometry, (.5, .5))
        right = self.point(geometry, RIGHT)

        async def next_marker(index):
            _, current = await self.see(codes[index])
            # No input into a resized, moved or replaced canvas. Do not
            # recalculate a later gesture on an unreviewed surface.
            require(current == geometry)

        await self.mouse("mouseMoved", left)
        await next_marker(1)
        await self.mouse("mousePressed", left, buttons=1, button="left", clickCount=1)
        await self.mouse("mouseReleased", left, button="left", clickCount=1)
        await next_marker(2)
        await self.mouse("mousePressed", left, buttons=1, button="left", clickCount=1)
        await self.mouse("mouseMoved", middle, buttons=1, button="left")
        await asyncio.sleep(.15)
        await self.mouse("mouseMoved", right, buttons=1, button="left")
        await self.mouse("mouseReleased", right, button="left", clickCount=1)
        await next_marker(3)
        await self.mouse("mouseWheel", right, deltaX=0, deltaY=120)
        await next_marker(4)
        await self.dispatch("Input.dispatchKeyEvent", type="keyDown", key=" ", code="Space",
                            windowsVirtualKeyCode=32, nativeVirtualKeyCode=32)
        await self.dispatch("Input.dispatchKeyEvent", type="keyUp", key=" ", code="Space",
                            windowsVirtualKeyCode=32, nativeVirtualKeyCode=32)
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
