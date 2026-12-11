import React, { useLayoutEffect, useRef } from "react";
import { Button } from "@mui/material";

// Only mounted after the hard desktop timeout. The existing video container
// retains its dimensions, controls, aspect ratio and fullscreen layout.
export default function DesktopLivestreamRestartOverlay({frame,onRestart,disabled=false}) {
  const ref=useRef(null);
  useLayoutEffect(() => {
    const canvas=ref.current;
    if (!canvas || !frame) return;
    canvas.width=frame.width;
    canvas.height=frame.height;
    try {canvas.getContext("2d")?.drawImage(frame,0,0);} catch {}
  },[frame]);
  return <>
    {frame && <canvas ref={ref} aria-hidden="true" style={{
      position:"absolute",inset:0,width:"100%",height:"100%",objectFit:"contain",
      background:"#000",zIndex:12,pointerEvents:"none",
    }}/>}
    <Button variant="contained" disabled={disabled} onClick={onRestart}
      data-testid="desktop-livestream-restart"
      sx={{position:"absolute",zIndex:40,left:"50%",top:"50%",transform:"translate(-50%, -50%)",
        minHeight:44,textTransform:"none",whiteSpace:"nowrap",background:"rgba(15,23,42,0.82)",
        color:"#fff","&:hover":{background:"rgba(15,23,42,0.92)"}}}>
      Start livestream
    </Button>
  </>;
}
