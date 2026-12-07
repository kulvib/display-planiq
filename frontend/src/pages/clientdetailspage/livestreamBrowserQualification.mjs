// Isolated machine browser page. Actual Hls.js + requestVideoFrameCallback,
// never a manifest-only readiness flag. No user identity, API token or pixels.
import { bindLivestreamFrameObservation } from "./frame.mjs";

const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const integer = n => Number.isSafeInteger(n) && n > 0 && n <= 16384;

export async function provePlayback({video, Hls, configuration, documentRef = document,
                                     clock = () => performance.now(), wait = delay}) {
  if (!Hls?.isSupported() || !integer(configuration.width) || !integer(configuration.height))
    throw Error("unsupported-browser-qualification");
  const hls = new Hls({enableWorker:true, lowLatencyMode:false, maxBufferLength:12,
    maxMaxBufferLength:32, backBufferLength:12, maxLiveSyncPlaybackRate:1,
    startPosition:0});
  let fatal = false, callback = null, first = null, last = null, samples = 0;
  const observer = bindLivestreamFrameObservation(video, {documentRef});
  const observe = (_now, metadata) => {
    if (documentRef.visibilityState === "visible" && !video.paused && !video.seeking
        && video.readyState >= 2 && integer(metadata?.width) && integer(metadata?.height)
        && Number.isFinite(metadata?.mediaTime) && metadata.mediaTime >= 0
        && Number.isSafeInteger(metadata?.presentedFrames) && metadata.presentedFrames > 0) {
      const current = {width:metadata.width,height:metadata.height,
        mediaTime:metadata.mediaTime,presentedFrames:metadata.presentedFrames};
      if (!first) first = current;
      if (!last || (current.mediaTime > last.mediaTime && current.presentedFrames > last.presentedFrames)) {
        last = current;
        samples++;
      }
    }
    callback = video.requestVideoFrameCallback(observe);
  };
  try {
    video.muted = true;
    video.playsInline = true;
    hls.on(Hls.Events.ERROR, (_event, data) => {if (data?.fatal) fatal = true;});
    callback = video.requestVideoFrameCallback(observe);
    hls.attachMedia(video);
    hls.loadSource("./index.m3u8");
    const start = clock();
    // Never use a loaded manifest, successful play() or configured geometry as
    // proof. Require independently advancing presented frames and media time.
    while (clock() - start < 20000 && !fatal) {
      if (video.readyState >= 2 && video.paused && !video.ended) {
        try { await video.play(); } catch { /* bounded loop, no false proof */ }
      }
      const result = observer.snapshot();
      if (first && last && samples >= 3 && last.mediaTime - first.mediaTime >= .2
          && last.presentedFrames - first.presentedFrames >= 2 && result?.progressed === true) {
        const w = configuration.width, h = configuration.height;
        if (![video.videoWidth,result.width,result.mediaWidth,first.width,last.width].every(n=>n===w)
            || ![video.videoHeight,result.height,result.mediaHeight,first.height,last.height].every(n=>n===h)
            || documentRef.visibilityState !== "visible"
            || getComputedStyle(video).objectFit !== "contain")
          throw Error("native-geometry-differs");
        return {width:w,height:h,presented_frames:last.presentedFrames-first.presentedFrames+1,
          media_advance_ms:Math.round((last.mediaTime-first.mediaTime)*1000),
          decoded_frames:video.getVideoPlaybackQuality().totalVideoFrames,
          object_fit:"contain"};
      }
      await wait(50);
    }
    throw Error("actual-frames-not-observed");
  } finally {
    if (callback !== null) video.cancelVideoFrameCallback(callback);
    observer.dispose();
    hls.destroy();
    video.pause();
    video.removeAttribute("src");
    video.load();
  }
}

async function main() {
  const configuration = await (await fetch("./config.json", {cache:"no-store"})).json();
  const metrics = await provePlayback({video:document.querySelector("video"), Hls:window.Hls, configuration});
  await fetch("./result", {method:"POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({nonce:configuration.nonce, metrics}),cache:"no-store"});
}
if (typeof window !== "undefined" && document.querySelector("video")) {
  main().catch(() => { /* no synthetic success or raw media diagnostics */ });
}
