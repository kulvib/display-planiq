// Same CSS-pixel semantics and 25–200% range as the native RDP viewport.
export const ZOOM_LEVELS = Object.freeze([25,50,75,100,125,150,175,200]);
export function validLivestreamMode(mode,zoom=100) {
  return mode==="fit" || mode==="native" ||
    (mode==="zoom" && Number.isInteger(zoom) && zoom>=25 && zoom<=200);
}
export function calculateLivestreamViewport(sourceWidth,sourceHeight,viewportWidth,viewportHeight,mode="fit",zoom=100) {
  if ([sourceWidth,sourceHeight,viewportWidth,viewportHeight].some(n=>!Number.isFinite(n)||n<=0||n>32768)
      || sourceWidth<16 || sourceHeight<16 || !validLivestreamMode(mode,zoom)) return null;
  if (mode==="native") return {width:sourceWidth,height:sourceHeight};
  const scale=mode==="zoom" ? Math.min(zoom/100,32768/sourceWidth,32768/sourceHeight)
    : Math.min(1,viewportWidth/sourceWidth,viewportHeight/sourceHeight);
  return {width:Math.max(1,Math.floor(sourceWidth*scale)),height:Math.max(1,Math.floor(sourceHeight*scale))};
}
export function fullscreenElement(doc) {
  return doc.fullscreenElement || doc.webkitFullscreenElement || null;
}
export async function toggleLivestreamFullscreen(container,video,doc=document) {
  if (!container) return false;
  if (fullscreenElement(doc)===container) {
    if (typeof doc.exitFullscreen==="function") await doc.exitFullscreen();
    else if (typeof doc.webkitExitFullscreen==="function") await doc.webkitExitFullscreen();
    else return false;
    return true;
  }
  // Prefer element fullscreen. Native-video-only Safari has no DOM toolbar.
  if (typeof container.requestFullscreen==="function" && doc.fullscreenEnabled!==false) {
    await container.requestFullscreen();
    return true;
  }
  if (typeof container.webkitRequestFullscreen==="function" && doc.webkitFullscreenEnabled!==false) {
    await container.webkitRequestFullscreen();
    return true;
  }
  if (typeof video?.webkitEnterFullscreen==="function") {
    video.webkitEnterFullscreen();
    return true;
  }
  return false;
}
