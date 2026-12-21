"""Independent actual browser compositor observation for native RDP qualification.

The caller must own an isolated browser and an already-authorized RDP session.
This module neither creates a human login nor grants transport/input authority.
Only geometry and a match against the fixed synthetic client challenge leave
the process. A match is not a release PASS without the authenticated job,
client-side challenge lifecycle and independently verified session binding.
"""
import math

from .browser_document import _frame, _rpc, _url_identity
from .browser_pixels import observe_png, require
from .remote_desktop_visual_pattern import valid_marker

# Fixed isolated-world DOM inspection. No arbitrary page code or credentials.
EXPRESSION = """(() => {
  const frames = document.querySelectorAll('iframe[title="ClientFlow Remote Desktop"]');
  if (frames.length !== 1 || document.visibilityState !== 'visible') return null;
  const f = frames[0], d = f.contentDocument, w = f.contentWindow;
  if (!d || !w || d.visibilityState !== 'visible' || d.readyState !== 'complete') return null;
  const canvas = d.querySelector('#viewport > canvas#canvas');
  const v = d.getElementById('viewport'), status = d.getElementById('status');
  if (!canvas || canvas.tagName !== 'CANVAS' || !v || !status || !status.hidden) return null;
  const fr = f.getBoundingClientRect(), cr = canvas.getBoundingClientRect(), vr = v.getBoundingClientRect();
  const fs = getComputedStyle(f), vs = w.getComputedStyle(v);
  if (fs.transform!=='none'||fs.filter!=='none'||Number(fs.opacity)!==1||
      vs.transform!=='none'||vs.filter!=='none'||Number(vs.opacity)!==1||
      v.clientLeft!==0||v.clientTop!==0||v.scrollLeft!==0||v.scrollTop!==0) return null;
  if (Math.abs(fr.width-w.innerWidth)>1 || Math.abs(fr.height-w.innerHeight)>1 ||
      f.clientLeft!==0 || f.clientTop!==0) return null;
  const points = [[.125,.125],[.875,.125],[.125,.875],[.875,.875],[.5,.5],[.25,.5],[.75,.5]];
  const unoccluded = points.every(([a,b]) => {
    const x=cr.left+cr.width*a, y=cr.top+cr.height*b;
    return d.elementFromPoint(x,y)===canvas && document.elementFromPoint(fr.left+x,fr.top+y)===f;
  });
  const cs=w.getComputedStyle(canvas);
  if(cs.visibility!=='visible'||cs.display==='none'||Number(cs.opacity)!==1||
     cs.transform!=='none'||cs.filter!=='none') return null;
  return {source_width:canvas.width,source_height:canvas.height,
    left:fr.left+cr.left,top:fr.top+cr.top,width:cr.width,height:cr.height,
    viewport_left:fr.left+vr.left,viewport_top:fr.top+vr.top,
    viewport_width:v.clientWidth,viewport_height:v.clientHeight,
    unoccluded,fullscreen:!!document.fullscreenElement?.contains(f)};
})()"""

FIELDS = {"source_width","source_height","left","top","width","height",
          "viewport_left","viewport_top","viewport_width","viewport_height","unoccluded","fullscreen"}


def _tree(result, expected_page, expected_viewer):
    root = result["frameTree"]
    outer = _frame(result)
    require(outer[2] == expected_page)
    matches = [child["frame"] for child in root.get("childFrames", [])
               if child["frame"].get("url") == expected_viewer]
    require(len(matches) == 1)
    inner = matches[0]
    require(inner.get("parentId") == outer[0] and not inner.get("unreachableUrl")
            and not inner.get("urlFragment")
            and isinstance(inner.get("id"),str) and bool(inner["id"])
            and isinstance(inner.get("loaderId"),str) and bool(inner["loaderId"]))
    return outer, inner["id"], inner["loaderId"]


OBSERVATION_PHASES = frozenset(["not_started","input_focus_outer","input_focus_inner","frame_anchor","document_identity","frame_tree_before","isolated_world","geometry_before_dom","geometry_before_layout","screenshot","png_decode_and_marker","geometry_after_dom","geometry_after_layout","frame_tree_after","stable_geometry","marker_match","marker_uniform","marker_nonuniform_mismatch","pointer_marker_mismatch","geometry_before_surface","geometry_before_source","geometry_before_viewport","geometry_before_coordinates","geometry_before_mode","geometry_before_scale","geometry_before_centering","geometry_before_outer_viewport","geometry_before_bounds","geometry_before_sample","geometry_after_surface","geometry_after_source","geometry_after_viewport","geometry_after_coordinates","geometry_after_mode","geometry_after_scale","geometry_after_centering","geometry_after_outer_viewport","geometry_after_bounds","geometry_after_sample"])


def _clip(value, metrics, source, *, mode="fit", zoom=100, expected_fullscreen=None,
          diagnostic=None):
    def mark(phase):
        if diagnostic is not None:
            diagnostic(phase)

    mark("surface")
    require(isinstance(value,dict) and set(value)==FIELDS
            and value["unoccluded"] is True and type(value["fullscreen"]) is bool)
    mark("source")
    sw,sh = source
    require(all(type(n) is int and 16<=n<=8192 for n in source)
            and sw*sh<=32*1024*1024)
    require(all(type(value[k]) is int for k in ("source_width","source_height",
                                               "viewport_width","viewport_height"))
            and (value["source_width"],value["source_height"])==source)
    mark("viewport")
    vw,vh = value["viewport_width"],value["viewport_height"]
    require(32<=vw<=16384 and 32<=vh<=16384)
    mark("coordinates")
    x,y,w,h,vx,vy = (value[k] for k in ("left","top","width","height","viewport_left","viewport_top"))
    require(all(type(v) in (int,float) and math.isfinite(v) for v in (x,y,w,h,vx,vy)))
    mark("mode")
    require(expected_fullscreen is None or type(expected_fullscreen) is bool)
    require(expected_fullscreen is None or value["fullscreen"] is expected_fullscreen)
    require(mode in ("fit","native","zoom") and type(zoom) is int and 25<=zoom<=200)
    mark("scale")
    scale = min(1,vw/sw,vh/sh) if mode=="fit" else 1 if mode=="native" else zoom/100
    expected_w,expected_h=math.floor(sw*scale),math.floor(sh*scale)
    require(w==expected_w and h==expected_h)
    mark("centering")
    # Only complete unscrolled challenge surfaces can be qualified.
    # This does not restrict ordinary operator scroll or zoom.
    require(0<w<=vw and 0<h<=vh
            and abs(x-(vx+(vw-w)/2))<=1 and abs(y-(vy+(vh-h)/2))<=1)
    mark("outer_viewport")
    viewport=metrics["cssVisualViewport"]
    px,py,pw,ph,scale=(viewport[k] for k in ("pageX","pageY","clientWidth","clientHeight","scale"))
    require(all(type(n) in (int,float) and math.isfinite(n) for n in (px,py,pw,ph,scale))
            and 0<=px<=10000000 and 0<=py<=10000000
            and 32<=pw<=16384 and 32<=ph<=16384 and scale==1)
    mark("bounds")
    require(vx>=0 and vy>=0 and vx+vw<=pw+0.01 and vy+vh<=ph+0.01
            and x>=0 and y>=0 and x+w<=pw+0.01 and y+h<=ph+0.01)
    mark("sample")
    left,top=math.ceil(px+x),math.ceil(py+y)
    width,height=math.floor(px+x+w)-left,math.floor(py+y+h)-top
    require(width>=192 and height>=64)
    sample_scale=min(1,480/max(width,height))
    require(width*sample_scale>=193 and height*sample_scale>=65)
    return {"x":left,"y":top,"width":width,"height":height,"scale":sample_scale}


async def _observe_native_surface(socket, *, page_url, viewer_url, marker, source,
                                  mode="fit", zoom=100, expected_fullscreen=None,
                                  expected_tree=None, diagnostic=None, pointer_marker=None):
    """Read an exact fully visible RDP canvas twice around a real CDP pixel capture.

    The socket is an existing caller-owned dedicated Chrome page connection;
    never discover or attach to a user's or the kiosk's debugging port here.
    Caller supplies its independently verified expected source dimensions.
    All calls must run under the caller's bounded job deadline.
    """
    def mark(phase):
        if diagnostic is not None:
            diagnostic(phase)

    mark("document_identity")
    require(valid_marker(marker) and isinstance(source,tuple) and len(source)==2
            and (pointer_marker is None or
                 (valid_marker(pointer_marker) and pointer_marker != marker)))
    outer_url,inner_url=_url_identity(page_url),_url_identity(viewer_url)
    require(outer_url[:3]==inner_url[:3]
            and inner_url[3:]==("/native-rdp/viewer.html","",""))
    mark("frame_tree_before")
    before=_tree(await _rpc(socket,101,"Page.getFrameTree"),outer_url,viewer_url)
    require(expected_tree is None or before==expected_tree)
    mark("isolated_world")
    world=await _rpc(socket,102,"Page.createIsolatedWorld",
                    {"frameId":before[0][0],"worldName":"clientflow-rdp-pixel-observation"})
    context=world.get("executionContextId")
    require(type(context) is int and context>0)

    async def geometry(ident, prefix):
        mark(prefix+"_dom")
        response=await _rpc(socket,ident,"Runtime.evaluate",{"expression":EXPRESSION,
            "contextId":context,"returnByValue":True,"silent":True,"awaitPromise":False})
        require("exceptionDetails" not in response)
        value=response.get("result",{}).get("value")
        mark(prefix+"_layout")
        clip=_clip(value,await _rpc(socket,ident+1,"Page.getLayoutMetrics"),source,
                   mode=mode,zoom=zoom,expected_fullscreen=expected_fullscreen,
                   diagnostic=lambda phase: mark(prefix+"_"+phase))
        return value,clip

    value,clip=await geometry(103,"geometry_before")
    mark("screenshot")
    screenshot=await _rpc(socket,105,"Page.captureScreenshot",
        {"format":"png","fromSurface":True,"captureBeyondViewport":False,"clip":clip})
    mark("png_decode_and_marker")
    proof=observe_png(screenshot.get("data"),clip,marker=marker,
                      **({"pointer_marker":pointer_marker} if pointer_marker is not None else {}))
    del screenshot
    after_value,after_clip=await geometry(106,"geometry_after")
    mark("frame_tree_after")
    after=_tree(await _rpc(socket,108,"Page.getFrameTree"),outer_url,viewer_url)
    mark("stable_geometry")
    require(before==after and value==after_value and clip==after_clip)
    mark("marker_match")
    if proof["nonuniform"] is not True:
        mark("marker_uniform")
        require(False)
    if proof["marker_visible"] is not True:
        mark("marker_nonuniform_mismatch")
        require(False)
    if pointer_marker is not None and proof.get("pointer_marker_visible") is not True:
        mark("pointer_marker_mismatch")
        require(False)
    summary = {"source_width":source[0],"source_height":source[1],
            "display_width":value["width"],"display_height":value["height"],
            "actual_compositor_challenge_match":True,"fullscreen":value["fullscreen"],
            "display_mode":mode,"zoom_percent":zoom if mode=="zoom" else None}
    # Geometry and tree are local driver inputs, not exported qualification
    # evidence. Only the public summary crosses the observation boundary.
    return summary, value, before


async def observe_native_surface(socket, *, page_url, viewer_url, marker, source,
                                 mode="fit", zoom=100, expected_fullscreen=None):
    summary, _, _ = await _observe_native_surface(socket, page_url=page_url,
        viewer_url=viewer_url, marker=marker, source=source, mode=mode,
        zoom=zoom, expected_fullscreen=expected_fullscreen)
    return summary
