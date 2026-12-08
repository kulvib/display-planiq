/**
 * Observe actual browser video presentation callbacks, not a loaded manifest,
 * buffered segment, playing event, or configured client resolution.
 * Content-free, local only, no polling or persistence. Unsupported browsers
 * keep ordinary playback but provide no presentation observation.
 */
export const LIVE_FRAME_MAX_AGE_MS = 5000;

export function bindLivestreamFrameObservation(video, {documentRef = document, onObservation = () => {},
  maxFrameAgeMs = 0, clock = () => performance.now(), scheduleTimeout = setTimeout,
  cancelTimeout = clearTimeout} = {}) {
  let disposed = false, callback = null, epoch = 0, previous = null, published = null;
  let freshnessTimer = null, lastAdvance = null;
  const freshnessEnabled = Number.isFinite(maxFrameAgeMs) && maxFrameAgeMs > 0;
  function clearFreshness() {
    if (freshnessTimer !== null) cancelTimeout(freshnessTimer);
    freshnessTimer = lastAdvance = null;
  }
  function checkFreshness() {
    freshnessTimer = null;
    if (disposed || lastAdvance === null) return;
    const remaining = maxFrameAgeMs - (clock() - lastAdvance);
    if (remaining > 0) {
      freshnessTimer = scheduleTimeout(checkFreshness, remaining);
      return;
    }
    // Require two fresh samples after the old stream stopped progressing.
    previous = null;
    lastAdvance = null;
    publish(null);
  }
  function noteAdvance() {
    if (!freshnessEnabled) return;
    lastAdvance = clock();
    if (freshnessTimer === null) freshnessTimer = scheduleTimeout(checkFreshness, maxFrameAgeMs);
  }
  const supported = typeof video.requestVideoFrameCallback === "function" &&
    typeof video.cancelVideoFrameCallback === "function";
  const visible = () => documentRef.visibilityState !== "hidden";
  const dimension = n => Number.isSafeInteger(n) && n > 0 && n <= 16384;
  function publish(value) {
    if (JSON.stringify(value) === JSON.stringify(published)) return;
    published = value;
    onObservation(value);
  }
  function schedule() {
    if (!supported || disposed || !visible() || callback !== null) return;
    const generation = epoch;
    callback = video.requestVideoFrameCallback((_now, metadata) => {
      if (disposed || generation !== epoch) return;
      callback = null;
      if (visible() && !video.paused && !video.seeking && video.readyState >= 2 &&
          dimension(video.videoWidth) && dimension(video.videoHeight) &&
          dimension(metadata?.width) && dimension(metadata?.height) &&
          Number.isFinite(metadata?.mediaTime) && metadata.mediaTime >= 0 &&
          Number.isSafeInteger(metadata?.presentedFrames) && metadata.presentedFrames > 0) {
        const sample = {width:video.videoWidth, height:video.videoHeight,
          mediaWidth:metadata.width, mediaHeight:metadata.height,
          mediaTime:metadata.mediaTime, presentedFrames:metadata.presentedFrames};
        const sameGeometry = previous && ["width","height","mediaWidth","mediaHeight"]
          .every(key => previous[key] === sample[key]);
        const advanced = Boolean(sameGeometry && sample.mediaTime > previous.mediaTime &&
          sample.presentedFrames > previous.presentedFrames);
        const sameCounter = Boolean(sameGeometry && sample.presentedFrames === previous.presentedFrames &&
          sample.mediaTime === previous.mediaTime);
        if (advanced) noteAdvance();
        publish({width:sample.width, height:sample.height, mediaWidth:sample.mediaWidth,
          mediaHeight:sample.mediaHeight, progressed:advanced || (sameCounter && published?.progressed === true)});
        previous = sample;
      }
      schedule();
    });
  }
  function reset() {
    clearFreshness();
    epoch++;
    if (callback !== null) video.cancelVideoFrameCallback(callback);
    callback = null;
    previous = null;
    publish(null);
    schedule();
  }
  const events = ["emptied", "seeking", "pause"];
  for (const event of events) video.addEventListener(event, reset);
  documentRef.addEventListener("visibilitychange", reset);
  schedule();
  return {
    snapshot: () => published ? {...published} : null,
    reset,
    dispose() {
      if (disposed) return;
      disposed = true;
      clearFreshness();
      epoch++;
      if (callback !== null) video.cancelVideoFrameCallback(callback);
      callback = null;
      previous = published = null;
      for (const event of events) video.removeEventListener(event, reset);
      documentRef.removeEventListener("visibilitychange", reset);
    },
  };
}
