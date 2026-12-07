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
  const fr = f.getBoundingClientRect(), cr = canvas.getBoundingClientRect();
  if (Math.abs(fr.width-w.innerWidth)>1 || Math.abs(fr.height-w.innerHeight)>1 ||
      f.clientLeft!==0 || f.clientTop!==0) return null;
  const points = [[.125,.125],[.875,.125],[.125,.875],[.875,.875],[.5,.5]];
  const unoccluded = points.every(([a,b]) => {
    const x=cr.left+cr.width*a, y=cr.top+cr.height*b;
    return d.elementFromPoint(x,y)===canvas && document.elementFromPoint(fr.left+x,fr.top+y)===f;
  });
  const cs=w.getComputedStyle(canvas);
  if(cs.visibility!=='visible'||cs.display==='none'||Number(cs.opacity)!==1||
     cs.transform!=='none'||cs.filter!=='none') return null;
  return {source_width:canvas.width,source_height:canvas.height,
    left:fr.left+cr.left,top:fr.top+cr.top,width:cr.width,height:cr.height,
    viewport_width:v.clientWidth,viewport_height:v.clientHeight,
    unoccluded,fullscreen:!!document.fullscreenElement?.contains(f)};
})()"""

FIELDS = {"source_width","source_height","left","top","width","height",
          "viewport_width","viewport_height","unoccluded","fullscreen"}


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


def _clip(value, metrics, source):
    require(isinstance(value,dict) and set(value)==FIELDS
            and value["unoccluded"] is True and type(value["fullscreen"]) is bool)
    sw,sh = source
    require(all(type(n) is int and 16<=n<=8192 for n in source)
            and sw*sh<=32*1024*1024)
    require(all(type(value[k]) is int for k in ("source_width","source_height",
                                               "viewport_width","viewport_height"))
            and (value["source_width"],value["source_height"])==source)
    vw,vh = value["viewport_width"],value["viewport_height"]
    require(32<=vw<=16384 and 32<=vh<=16384)
    x,y,w,h = (value[k] for k in ("left","top","width","height"))
    require(all(type(v) in (int,float) and math.isfinite(v) for v in (x,y,w,h)))
    fit = min(1,vw/sw,vh/sh)
    require(abs(w-math.floor(sw*fit))<=1 and abs(h-math.floor(sh*fit))<=1)
    viewport=metrics["cssVisualViewport"]
    px,py,pw,ph,scale=(viewport[k] for k in ("pageX","pageY","clientWidth","clientHeight","scale"))
    require(all(type(n) in (int,float) and math.isfinite(n) for n in (px,py,pw,ph,scale))
            and 0<=px<=10000000 and 0<=py<=10000000
            and 32<=pw<=16384 and 32<=ph<=16384 and scale==1)
    require(x>=0 and y>=0 and x+w<=pw+0.01 and y+h<=ph+0.01)
    left,top=math.ceil(px+x),math.ceil(py+y)
    width,height=math.floor(px+x+w)-left,math.floor(py+y+h)-top
    require(width>=192 and height>=64)
    sample_scale=min(1,480/max(width,height))
    require(width*sample_scale>=193 and height*sample_scale>=65)
    return {"x":left,"y":top,"width":width,"height":height,"scale":sample_scale}


async def observe_native_surface(socket, *, page_url, viewer_url, marker, source):
    """Read the exact fitted RDP canvas twice around a real CDP pixel capture.

    The socket is an existing caller-owned dedicated Chrome page connection;
    never discover or attach to a user's or the kiosk's debugging port here.
    Caller supplies its independently verified expected source dimensions.
    All calls must run under the caller's bounded job deadline.
    """
    require(valid_marker(marker) and isinstance(source,tuple) and len(source)==2)
    outer_url,inner_url=_url_identity(page_url),_url_identity(viewer_url)
    require(outer_url[:3]==inner_url[:3]
            and inner_url[3:]==("/native-rdp/viewer.html","",""))
    before=_tree(await _rpc(socket,101,"Page.getFrameTree"),outer_url,viewer_url)
    world=await _rpc(socket,102,"Page.createIsolatedWorld",
                    {"frameId":before[0][0],"worldName":"clientflow-rdp-pixel-observation"})
    context=world.get("executionContextId")
    require(type(context) is int and context>0)

    async def geometry(ident):
        response=await _rpc(socket,ident,"Runtime.evaluate",{"expression":EXPRESSION,
            "contextId":context,"returnByValue":True,"silent":True,"awaitPromise":False})
        require("exceptionDetails" not in response)
        value=response.get("result",{}).get("value")
        clip=_clip(value,await _rpc(socket,ident+1,"Page.getLayoutMetrics"),source)
        return value,clip

    value,clip=await geometry(103)
    screenshot=await _rpc(socket,105,"Page.captureScreenshot",
        {"format":"png","fromSurface":True,"captureBeyondViewport":False,"clip":clip})
    proof=observe_png(screenshot.get("data"),clip,marker=marker)
    del screenshot
    after_value,after_clip=await geometry(106)
    after=_tree(await _rpc(socket,108,"Page.getFrameTree"),outer_url,viewer_url)
    require(before==after and value==after_value and clip==after_clip)
    require(proof["marker_visible"] is True and proof["nonuniform"] is True)
    return {"source_width":source[0],"source_height":source[1],
            "display_width":value["width"],"display_height":value["height"],
            "actual_compositor_challenge_match":True,"fullscreen":value["fullscreen"]}
