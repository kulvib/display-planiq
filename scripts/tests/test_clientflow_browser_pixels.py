"""Strict bounded decoder; actual browser capture is exercised in CDP tests."""
import base64
from pathlib import Path
import struct
import sys
import zlib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client/runtime"))
from clientflow_runtime import browser_pixels as pixels


def chunk(kind, raw):
    return struct.pack(">I", len(raw)) + kind + raw + struct.pack(">I", zlib.crc32(kind + raw))


def png(*, uniform=False, width=128, height=72, filter_byte=0, extra=b""):
    first = bytes((0, 0, 0)) * (width // 2)
    second = bytes((0, 0, 0) if uniform else (200, 200, 200)) * (width - width // 2)
    scan = (bytes([filter_byte]) + first + second) * height + extra
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) \
        + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b"")


CLIP = {"width": 1920, "height": 1080}


def test_decoder_observes_actual_pixels_not_just_png_header():
    assert pixels.observe_png(base64.b64encode(png()).decode(), CLIP) == {
        "sample_width":128, "sample_height":72, "viewport_width":1920,
        "viewport_height":1080, "nonuniform":True}
    assert pixels.observe_png(base64.b64encode(png(uniform=True)).decode(), CLIP)["nonuniform"] is False


@pytest.mark.parametrize("raw", [b"", png()[:-1], png()+b"extra", png(width=513),
    png(width=32, height=18), png(height=128), png(filter_byte=5), png(extra=b"x")])
def test_bad_truncated_oversized_wrong_geometry_or_extra_data_cannot_pass(raw):
    with pytest.raises((ValueError, zlib.error)):
        pixels.observe_png(base64.b64encode(raw).decode(), CLIP)


def test_tampered_crc_and_invalid_viewport_are_denied():
    raw = bytearray(png())
    raw[29] ^= 1
    with pytest.raises(ValueError):
        pixels.observe_png(base64.b64encode(raw).decode(), CLIP)
    view = {"pageX":0, "pageY":0, "clientWidth":1920, "clientHeight":1080, "scale":1}
    assert pixels.clip_for_viewport({"cssVisualViewport":view})["scale"] == 128/1920
    for changes in ({"clientWidth":0},{"clientHeight":True},{"scale":2},{"pageX":float("inf")}):
        with pytest.raises(ValueError):
            pixels.clip_for_viewport({"cssVisualViewport":{**view, **changes}})


def test_bounded_png_matches_same_visual_challenge_not_generic_nonuniformity():
    marker="010011100101010110101001"
    width,height=480,202
    row=b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in marker)
    def encode(scan):
        raw=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0)) \
            +chunk(b"IDAT",zlib.compress(scan))+chunk(b"IEND",b"")
        return base64.b64encode(raw).decode()
    clip={"width":2560,"height":1080}
    matching=pixels.observe_png(encode((b"\x00"+row)*height),clip,marker=marker)
    assert matching["marker_visible"] is True and matching["nonuniform"] is True
    assert not pixels.observe_png(encode((b"\x00"+row)*height),clip,marker="1"*24)["marker_visible"]
    mixed=(b"\x00"+row)*(height//2)+(b"\x00"+bytes((192,32,32))*width)*(height-height//2)
    assert not pixels.observe_png(encode(mixed),clip,marker=marker)["marker_visible"]


@pytest.mark.parametrize("source,viewport,mode,zoom,dimensions", [
    ((2560,1080),(1280,720),"fit",100,(1280,540)),
    ((1080,1920),(1280,960),"fit",100,(540,960)),
    ((640,480),(1280,720),"fit",100,(640,480)),
    ((2560,1080),(3000,1600),"native",100,(2560,1080)),
    ((2560,1080),(1600,900),"zoom",50,(1280,540)),
    ((1280,720),(2800,1600),"zoom",200,(2560,1440)),
])
@pytest.mark.parametrize("fullscreen", [False, True])
def test_native_rdp_canvas_modes_use_independent_geometry_and_fullscreen(source,viewport,mode,zoom,dimensions,fullscreen):
    from clientflow_runtime import native_rdp_browser_observation as rd
    sw,sh=source
    vw,vh=viewport
    w,h=dimensions
    value={"source_width":sw,"source_height":sh,"left":(vw-w)/2+10,"top":(vh-h)/2+20,
        "width":w,"height":h,"viewport_left":10,"viewport_top":20,
        "viewport_width":vw,"viewport_height":vh,"unoccluded":True,"fullscreen":fullscreen}
    metrics={"cssVisualViewport":{"pageX":0,"pageY":0,"clientWidth":vw+20,"clientHeight":vh+40,"scale":1}}
    clip=rd._clip(value,metrics,source,mode=mode,zoom=zoom,expected_fullscreen=fullscreen)
    assert abs(clip["width"]-w)<=1 and abs(clip["height"]-h)<=1
    for changes in ({"fullscreen":not fullscreen},{"unoccluded":False},{"width":w+2},
                    {"left":value["left"]+3},{"source_width":sw+1},
                    {"viewport_left":-100},{"viewport_width":w-1},
                    {"top":-10},{"height":float("nan")}):
        with pytest.raises(ValueError):
            rd._clip({**value,**changes},metrics,source,mode=mode,zoom=zoom,expected_fullscreen=fullscreen)


@pytest.mark.parametrize("failure", ["none","navigation","inner_navigation","geometry","wrong_source_before","wrong_source_after","wrong_marker","wrong_nonuniform_marker","wrong_mode","wrong_fullscreen","matching_pointer","wrong_pointer"])
def test_native_rdp_observation_requires_matching_pixels_and_stable_frame_tree(monkeypatch, failure):
    import asyncio
    from clientflow_runtime import native_rdp_browser_observation as rd
    marker="010011100101010110101001"
    outer="http://127.0.0.1:8123/clients/3"
    inner="http://127.0.0.1:8123/native-rdp/viewer.html"
    def tree(after):
        return {"frameTree":{"frame":{"id":"outer","loaderId":"outer2" if after and failure=="navigation" else "outer1","url":outer},
            "childFrames":[{"frame":{"id":"inner","loaderId":"inner2" if after and failure=="inner_navigation" else "inner1",
              "parentId":"outer","url":inner}}]}}
    geometry={"source_width":2560,"source_height":1080,"left":0,"top":90,"width":1280,"height":540,
              "viewport_left":0,"viewport_top":0,"viewport_width":1280,"viewport_height":720,
              "unoccluded":True,"fullscreen":True}
    metrics={"cssVisualViewport":{"pageX":0,"pageY":0,"clientWidth":1280,"clientHeight":720,"scale":1}}
    width,height=480,202
    row=b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20
                 for bit in ("1"*24 if failure=="wrong_marker" else
                             "".join("1" if bit=="0" else "0" for bit in marker)
                             if failure=="wrong_nonuniform_marker" else marker))
    pointer = "101100011010101001010110" if failure in ("matching_pointer","wrong_pointer") else None
    if pointer is not None:
        auxrow=b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in pointer)
        scan=b"".join(b"\x00"+(auxrow if (.30<=y/height<.44 or (.56<=y/height<.70 and failure=="matching_pointer")) else row) for y in range(height))
    else:
        scan=(b"\x00"+row)*height
    raw=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0)) \
        +chunk(b"IDAT",zlib.compress(scan))+chunk(b"IEND",b"")
    calls=[]
    async def rpc(socket,ident,method,params=None):
        calls.append(method)
        if method=="Page.getFrameTree": return tree(ident==108)
        if method=="Page.createIsolatedWorld": return {"executionContextId":2}
        if method=="Runtime.evaluate":
            mismatched_source = failure == "wrong_source_before" or (
                ident == 106 and failure == "wrong_source_after")
            return {"result":{"value":{**geometry, "left":1 if ident==106 and failure=="geometry" else 0,
                "source_width":300 if mismatched_source else geometry["source_width"]}}}
        if method=="Page.getLayoutMetrics": return metrics
        if method=="Page.captureScreenshot": return {"data":base64.b64encode(raw).decode()}
        pytest.fail("unexpected CDP action")
    monkeypatch.setattr(rd,"_rpc",rpc)
    phases=[]
    run=lambda:asyncio.run(rd._observe_native_surface(None,page_url=outer,viewer_url=inner,marker=marker,
        source=(2560,1080),mode="native" if failure=="wrong_mode" else "zoom",zoom=50,
        expected_fullscreen=failure!="wrong_fullscreen",diagnostic=phases.append,pointer_marker=pointer))[0]
    if failure in ("none","matching_pointer"):
        result=run()
        assert result=={"source_width":2560,"source_height":1080,"display_width":1280,"display_height":540,
            "actual_compositor_challenge_match":True,"fullscreen":True,"display_mode":"zoom","zoom_percent":50}
        assert calls.count("Page.captureScreenshot")==1
    else:
        with pytest.raises(ValueError):
            run()
    if failure=="wrong_marker":
        assert phases[-1]=="marker_uniform"
    elif failure=="wrong_nonuniform_marker":
        assert phases[-1]=="marker_nonuniform_mismatch"
    elif failure=="wrong_pointer":
        assert phases[-1]=="pointer_marker_mismatch"
    elif failure=="wrong_source_before":
        assert phases[-1]=="geometry_before_source"
        assert "Page.captureScreenshot" not in calls
    elif failure=="wrong_source_after":
        assert phases[-1]=="geometry_after_source"
        assert calls.count("Page.captureScreenshot")==1
    assert not any(method.startswith(("Input.","Emulation.")) for method in calls)



@pytest.mark.parametrize("failure", ["initial_navigation", "wrong_marker", "moved_canvas", "moved_before_pointer", "navigation_after_pointer", "pointer_position_missing"])
def test_fixed_native_browser_input_driver_fails_closed(monkeypatch, failure):
    import asyncio
    from clientflow_runtime import native_rdp_browser_exercise as driver
    outer="http://127.0.0.1:8123/clients/3"
    inner="http://127.0.0.1:8123/native-rdp/viewer.html"
    geometry={"source_width":640,"source_height":360,"left":100,"top":50,
        "width":640,"height":360,"viewport_left":100,"viewport_top":50,
        "viewport_width":640,"viewport_height":360,"unoccluded":True,"fullscreen":False}
    calls=[]
    observed=[]
    phases=driver.markers("a"*64)
    expected=(phases[0],phases[0],phases[0],driver.pointer_arm_marker("a"*64),*phases[1:])
    async def rpc(socket,ident,method,params=None):
        if method=="Page.getFrameTree":
            changed=failure=="initial_navigation" or (
                failure=="navigation_after_pointer" and bool(calls))
            return {"frameTree":{"frame":{"id":"outer","loaderId":"loader",
                "url":outer+"/changed" if changed else outer},
                "childFrames":[{"frame":{"id":"inner","loaderId":"inner-loader",
                  "parentId":"outer","url":inner}}]}}
        if method=="Page.createIsolatedWorld":
            return {"executionContextId":2}
        if method=="Runtime.evaluate":
            return {"result":{"value":{**geometry,
                "left":101 if failure=="moved_before_pointer" else 100}}}
        if method=="Page.getLayoutMetrics":
            return {"cssVisualViewport":{"pageX":0,"pageY":0,
                "clientWidth":840,"clientHeight":460,"scale":1}}
        assert method.startswith("Input.")
        calls.append((method,params))
        return {}
    async def see(socket, **kwargs):
        if failure=="wrong_marker":
            raise ValueError("wrong marker")
        if failure=="pointer_position_missing" and kwargs.get("pointer_marker") is not None:
            # The first synthetic preposition move does not prove delivery.
            # A missing pixel observation must never trigger the neutral click.
            kwargs["diagnostic"]("pointer_marker_mismatch")
            raise ValueError("missing position marker")
        index=len(observed)
        assert kwargs["marker"]==expected[index]
        observed.append(index)
        current={**geometry,"left":101 if index and failure=="moved_canvas" else 100}
        return {},current,kwargs["expected_tree"]
    monkeypatch.setattr(driver,"_rpc",rpc)
    monkeypatch.setattr(driver,"_observe_native_surface",see)
    monkeypatch.setattr(driver,"STEP_SECONDS",.25)
    with pytest.raises(ValueError):
        asyncio.run(driver.exercise_native_input(None,page_url=outer,viewer_url=inner,
                    source=(640,360),seed="a"*64))
    if failure in ("initial_navigation","wrong_marker","moved_before_pointer"):
        assert not calls
    else:
        # Navigation after the first actual event aborts immediately.
        # Changed geometry at the first preposition checkpoint aborts
        # before the center move or any click.
        assert len(calls)==1
        assert calls[0][0]=="Input.dispatchMouseEvent"
        assert calls[0][1]["x"]==580 and calls[0][1]["y"]==230


def test_pointer_bands_require_same_frame_both_primary_and_position():
    marker="010011100101010110101001"
    auxiliary="101100011010101001010110"
    width,height=480,202
    def row(code):
        return b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in code)
    def capture(upper,lower,outer=marker):
        scan=b"".join(b"\x00"+row(upper if .30<=y/height<.44 else
            lower if .56<=y/height<.70 else outer) for y in range(height))
        raw=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0)) \
            +chunk(b"IDAT",zlib.compress(scan))+chunk(b"IEND",b"")
        return base64.b64encode(raw).decode()
    clip={"width":2560,"height":1080}
    for upper,lower,outer,primary_ok,pointer_ok in (
        (auxiliary,auxiliary,marker,True,True),(auxiliary,marker,marker,True,False),
        (marker,auxiliary,marker,True,False),(marker,marker,marker,True,False),
        (auxiliary,auxiliary,"1"*24,False,True)):
        result=pixels.observe_png(capture(upper,lower,outer),clip,marker=marker,pointer_marker=auxiliary)
        assert result["marker_visible"] is primary_ok and result["pointer_marker_visible"] is pointer_ok
    assert "pointer_marker_visible" not in pixels.observe_png(capture(auxiliary,auxiliary),clip,marker=marker)
    for bad in (marker,"bad",True):
        with pytest.raises(ValueError):
            pixels.observe_png(capture(auxiliary,auxiliary),clip,marker=marker,pointer_marker=bad)
    with pytest.raises(ValueError):
        pixels.observe_png(capture(auxiliary,auxiliary),clip,pointer_marker=auxiliary)
