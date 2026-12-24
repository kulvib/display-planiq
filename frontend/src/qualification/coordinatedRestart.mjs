// The isolated physical worker checks the actual decoder and canvas sizes.
// Capture once at expiry, within the same negotiated display bounds. The
// ordinary UI keeps its 1920px preview and never allocates this canvas.
export function captureRestartFrame(video, doc = document) {
  if (!video || video.readyState < 2) return null;
  const {videoWidth: width, videoHeight: height} = video;
  if (![width, height].every(v => Number.isInteger(v) && v >= 16 && v <= 8192) ||
      width * height > 32 * 1024 * 1024) return null;
  try {
    const canvas = doc.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) return null;
    context.drawImage(video, 0, 0, width, height);
    return canvas;
  } catch {
    return null;
  }
}
