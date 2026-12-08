import React, { cloneElement, useCallback, useEffect, useRef, useState } from "react";
import { Box, Button, ButtonGroup, IconButton, Stack, Tooltip, Typography } from "@mui/material";
import AddIcon from "@mui/icons-material/Add";
import RemoveIcon from "@mui/icons-material/Remove";
import FitScreenIcon from "@mui/icons-material/FitScreen";
import FullscreenExitIcon from "@mui/icons-material/FullscreenExit";
import { calculateLivestreamViewport, fullscreenElement, toggleLivestreamFullscreen,
  validLivestreamMode, ZOOM_LEVELS } from "./livestreamViewport.mjs";

// The video remains mounted across every display mode. Only CSS dimensions
// change; no seek, HLS recreation, source resolution or client commands.
export default function LivestreamFullscreenViewport({containerRef,videoRef,mediaKey,active=true,statusMeta=null,children}) {
  const viewportRef=useRef(null);
  const dragRef=useRef(null);
  const [fullscreen,setFullscreen]=useState(false);
  const [geometry,setGeometry]=useState(null);
  const [viewport,setViewport]=useState(null);
  const [selection,setSelection]=useState(null);
  const [fullscreenError,setFullscreenError]=useState("");
  const mode=selection?.key===mediaKey ? selection.mode : "fit";
  const zoom=selection?.key===mediaKey ? selection.zoom : 100;
  const source=active && geometry?.key===mediaKey ? geometry : null;
  const dimensions=fullscreen && source && viewport
    ? calculateLivestreamViewport(source.width,source.height,viewport.width,viewport.height,mode,zoom)
    : null;
  const actualZoom=dimensions ? Math.round(dimensions.width/source.width*100) : null;
  const selectedZoom=mode==="zoom" ? zoom : actualZoom;

  useEffect(()=>{
    const video=videoRef.current,container=containerRef.current,element=viewportRef.current;
    if (!video || !container || !element) return undefined;
    let disposed=false;
    const syncSize=()=>{
      if(disposed) return;
      const width=element.clientWidth,height=element.clientHeight;
      setViewport(old=>old?.width===width && old?.height===height ? old : {width,height});
    };
    const syncGeometry=()=>{
      if(disposed) return;
      const width=video.videoWidth,height=video.videoHeight;
      const next=active && video.readyState>=2 && Number.isInteger(width) && Number.isInteger(height)
        && width>=16 && height>=16 && width<=16384 && height<=16384 ? {key:mediaKey,width,height} : null;
      setGeometry(old=>old?.key===next?.key && old?.width===next?.width && old?.height===next?.height ? old : next);
    };
    const clearGeometry=()=>setGeometry(null);
    const syncFullscreen=()=>{
      if(disposed) return;
      const entered=fullscreenElement(document)===container;
      setFullscreen(entered);
      if(!entered){
        setSelection(null);
        setFullscreenError("");
        dragRef.current=null;
        element.scrollLeft=0;
        element.scrollTop=0;
      }
      syncSize();
    };
    const events=["loadeddata","loadedmetadata","resize","playing"];
    events.forEach(event=>video.addEventListener(event,syncGeometry));
    video.addEventListener("emptied",clearGeometry);
    document.addEventListener("fullscreenchange",syncFullscreen);
    document.addEventListener("webkitfullscreenchange",syncFullscreen);
    const observer=typeof ResizeObserver==="function" ? new ResizeObserver(syncSize) : null;
    observer?.observe(element);
    window.addEventListener("resize",syncSize);
    const initial=requestAnimationFrame(()=>{syncFullscreen();syncGeometry();});
    return ()=>{
      disposed=true;
      cancelAnimationFrame(initial);
      observer?.disconnect();
      window.removeEventListener("resize",syncSize);
      document.removeEventListener("fullscreenchange",syncFullscreen);
      document.removeEventListener("webkitfullscreenchange",syncFullscreen);
      events.forEach(event=>video.removeEventListener(event,syncGeometry));
      video.removeEventListener("emptied",clearGeometry);
      dragRef.current=null;
    };
  },[active,mediaKey,containerRef,videoRef]);

  const choose=useCallback((nextMode,nextZoom=100)=>{
    if(!validLivestreamMode(nextMode,nextZoom))return;
    setSelection({key:mediaKey,mode:nextMode,zoom:nextZoom});
    const element=viewportRef.current;
    if(element && nextMode==="fit"){element.scrollLeft=0;element.scrollTop=0;}
  },[mediaKey]);
  const adjust=delta=>choose("zoom",Math.min(200,Math.max(25,(selectedZoom??100)+delta)));
  const exit=async()=>{
    try {
      if(!await toggleLivestreamFullscreen(containerRef.current,videoRef.current))
        throw new Error("fullscreen-unavailable");
    } catch {setFullscreenError("Fuldskærm kunne ikke afsluttes. Brug Esc.");}
  };
  const dragStart=event=>{
    const el=viewportRef.current;
    if(!fullscreen || event.pointerType!=="mouse" || event.button!==0 ||
        !el || (el.scrollWidth<=el.clientWidth && el.scrollHeight<=el.clientHeight))return;
    dragRef.current={id:event.pointerId,x:event.clientX,y:event.clientY,left:el.scrollLeft,top:el.scrollTop};
    el.setPointerCapture(event.pointerId);
    event.preventDefault();
  };
  const dragMove=event=>{
    const el=viewportRef.current,d=dragRef.current;
    if(!el || !d || event.pointerId!==d.id)return;
    el.scrollLeft=d.left+d.x-event.clientX;
    el.scrollTop=d.top+d.y-event.clientY;
  };
  const dragEnd=event=>{
    if(dragRef.current?.id!==event.pointerId)return;
    dragRef.current=null;
    const el=viewportRef.current;
    if(el?.hasPointerCapture(event.pointerId))el.releasePointerCapture(event.pointerId);
  };

  return <Box sx={{width:"100%",height:"100%",minWidth:0,minHeight:0,display:"flex",flexDirection:"column",bgcolor:"#000"}}>
    {fullscreen && <Stack direction="row" useFlexGap flexWrap="wrap" alignItems="center" gap={1}
      role="group" aria-label="Livestream fuldskærmsvisning"
      sx={{position:"relative",zIndex:50,flex:"0 0 auto",px:1,py:.75,color:"#fff",
        bgcolor:"#0b0f14",borderBottom:"1px solid rgba(148,163,184,0.3)",
        "& .MuiButton-root":{textTransform:"none",height:36},"& .MuiIconButton-root":{width:36,height:36}}}>
      <ButtonGroup size="small" variant="outlined" aria-label="Visning">
        <Button color={mode==="fit"?"primary":"inherit"} variant={mode==="fit"?"contained":"outlined"}
          startIcon={<FitScreenIcon/>} aria-pressed={mode==="fit"} disabled={!source}
          title="Tilpas uden opskalering" onClick={()=>choose("fit")}>Tilpas</Button>
        <Button color={mode==="native"?"primary":"inherit"} variant={mode==="native"?"contained":"outlined"}
          aria-pressed={mode==="native"} disabled={!source} title="Original pixelstørrelse (1:1)"
          onClick={()=>choose("native")}>1:1</Button>
      </ButtonGroup>
      <Stack direction="row" alignItems="center" role="group" aria-label="Zoom"
        sx={{border:"1px solid rgba(148,163,184,0.3)",borderRadius:1,height:36}}>
        <IconButton size="small" color="inherit" aria-label="Zoom ud"
          disabled={!dimensions || selectedZoom<=25} onClick={()=>adjust(-25)}><RemoveIcon fontSize="small"/></IconButton>
        <Box component="select" aria-label="Zoomniveau" disabled={!dimensions}
          value={mode==="zoom"?zoom:""} onChange={event=>choose("zoom",Number(event.target.value))}
          sx={{bgcolor:"#141d2b",color:"white",height:"100%",minWidth:76,px:.75,border:0,font:"inherit",fontSize:13}}>
          {mode!=="zoom" && <option value="">{actualZoom===null?"—":actualZoom+"%"}</option>}
          {Array.from(new Set([...ZOOM_LEVELS,...(mode==="zoom"?[zoom]:[])])).sort((a,b)=>a-b)
            .map(value=><option key={value} value={value}>{value}%</option>)}
        </Box>
        <IconButton size="small" color="inherit" aria-label="Zoom ind"
          disabled={!dimensions || selectedZoom>=200} onClick={()=>adjust(25)}><AddIcon fontSize="small"/></IconButton>
      </Stack>
      <Typography variant="body2" sx={{ml:"auto",whiteSpace:"nowrap",fontVariantNumeric:"tabular-nums"}}
        aria-label="Livestreamens billedopløsning">
        {source ? source.width+" × "+source.height : "—"}
      </Typography>
      <Tooltip title="Afslut fuldskærm">
        <IconButton size="small" color="inherit" aria-label="Afslut fuldskærm" onClick={()=>void exit()}>
          <FullscreenExitIcon/>
        </IconButton>
      </Tooltip>
      {fullscreenError && <Typography role="alert" variant="caption">{fullscreenError}</Typography>}
    </Stack>}
    {fullscreen && statusMeta && <Stack direction="row" alignItems="center" gap={1} flexWrap="wrap" useFlexGap
      data-testid="livestream-fullscreen-status" role="status" aria-live="polite"
      sx={{position:"relative",zIndex:50,flex:"0 0 auto",px:1.5,py:.75,
        bgcolor:statusMeta.severity==="success"?"#064e3b":statusMeta.severity==="error"?"#7f1d1d":
          ["warning","elevated"].includes(statusMeta.severity)?"#713f12":"#1e293b",color:"#fff",
        borderBottom:"1px solid rgba(148,163,184,0.3)",minWidth:0}}>
      <Typography variant="body2" sx={{fontWeight:800,flexShrink:0,maxWidth:"100%",overflowWrap:"anywhere"}}>
        {statusMeta.title}
      </Typography>
      {statusMeta.detail && <Typography variant="caption" sx={{minWidth:0,overflowWrap:"anywhere"}}>
        {statusMeta.detail}
      </Typography>}
    </Stack>}
    <Box ref={viewportRef} data-testid="livestream-zoom-viewport" tabIndex={fullscreen?0:undefined}
      aria-label={fullscreen?"Livestream billedområde – rul for at panorere":undefined}
      onPointerDown={dragStart} onPointerMove={dragMove} onPointerUp={dragEnd}
      onPointerCancel={dragEnd} onLostPointerCapture={dragEnd}
      sx={{flex:fullscreen?"1 1 0":"1 1 auto",width:"100%",height:fullscreen?undefined:"100%",minWidth:0,minHeight:0,
        overflow:fullscreen?"auto":"hidden",overscrollBehavior:"contain",
        cursor:fullscreen && dimensions && viewport &&
          (dimensions.width>viewport.width || dimensions.height>viewport.height)?"grab":"default"}}>
      <Box sx={{display:"flex",alignItems:"center",justifyContent:"center",minWidth:"100%",minHeight:"100%",
        width:dimensions?dimensions.width+"px":"100%",height:dimensions?dimensions.height+"px":"100%"}}>
        {cloneElement(children,{style:{...children.props.style,flexShrink:0,
          ...(dimensions?{width:dimensions.width+"px",height:dimensions.height+"px",
            maxWidth:"none",maxHeight:"none"}:{}),objectFit:"contain"}})}
      </Box>
    </Box>
  </Box>;
}
