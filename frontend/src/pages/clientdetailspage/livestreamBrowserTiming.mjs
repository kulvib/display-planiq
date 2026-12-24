/**
 * In-memory, bounded HLS.js live-edge latency observations (seconds).
 *
 * This is hls.latency (player-estimated live-edge position minus playhead),
 * NOT client capture-to-screen, HLS uploader age or network round-trip.
 * No identifiers, URLs, video data, additional requests or persistence.
 */
export function createLivestreamBrowserTiming(limit = 32) {
  if (!Number.isInteger(limit) || limit < 1 || limit > 128) {
    throw new RangeError("Invalid HLS observation limit");
  }
  const values = [];
  let ignored = 0;
  function quantile(p) {
    if (!values.length) return null;
    const sorted = [...values].sort((a, b) => a - b);
    const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(p * sorted.length) - 1));
    return Math.round(sorted[index] * 10) / 10;
  }
  return {
    observe(seconds) {
      if (!Number.isFinite(seconds) || seconds < 0 || seconds > 120) {
        ignored++;
        return false;
      }
      values.push(seconds);
      if (values.length > limit) values.shift();
      return true;
    },
    snapshot() {
      return { samples: values.length, ignored, p50Seconds: quantile(0.5), p95Seconds: quantile(0.95) };
    },
    reset() {
      values.length = 0;
      ignored = 0;
    },
  };
}

// 63D-73A: local HLS.js reserve gate. No extra requests, storage or timers.
export function contiguousVideoBuffer(video) {
  const time = video.currentTime;
  if (!Number.isFinite(time)) return null;
  try {
    for (let i = 0; i < video.buffered.length; i++) {
      const start = video.buffered.start(i);
      const end = video.buffered.end(i);
      if (start <= time + 0.05 && time < end) {
        return { start, end, ahead: Math.max(0, end - Math.max(start, time)) };
      }
    }
  } catch { /* MediaSource may be detached during recovery. */ }
  return null;
}

export function latestManifestSegment(details) {
  const fragments = details?.fragments;
  const sn = Array.isArray(fragments) && fragments.length ? fragments[fragments.length - 1]?.sn : null;
  return Number.isSafeInteger(sn) && sn >= 0 ? sn : null;
}

export function hlsHttpTransportLabel(url, base) {
  try {
    const protocol = new URL(url, base).protocol;
    return protocol === "https:" ? "HTTPS" : protocol === "http:" ? "HTTP" : null;
  } catch { return null; }
}

export function createHlsReserveController(video, { recoverDisjointRefill = false, onReady = () => {}, onBuffering = () => {}, onTapRequired = () => {}, onSnapshot = () => {}, now = () => performance.now() } = {}) {
  let duration = 2;
  let segments = 2;
  let phase = "priming";
  let pending = false;
  let blocked = false;
  let disposed = false;
  let epoch = 0;
  let ready = false;
  let stableSince = null;
  let refills = 0;
  let stalls = 0;
  let stallStarted = null;
  let stalledMs = 0;
  let lastSampleAt = -Infinity;
  let rate = 1;
  let liveRecoveryHeld = false;
  let visibilityDocument = null;
  let detachVisibility = () => {};
  let observeVisibleProgress = () => {};
  const hidden = () => visibilityDocument?.visibilityState === "hidden";
  const minimum = () => duration * segments;
  const buffer = () => contiguousVideoBuffer(video);
  // Container timestamps may differ by a few frames from EXTINF/targetduration.
  const enough = (range) => Boolean(range && range.ahead >= minimum() - 0.05);
  function setRate(value) {
    if (rate === value && video.playbackRate === value) return;
    try { video.playbackRate = value; rate = value; } catch { rate = 1; }
  }
  function snapshot() {
    return {
      phase, aheadSeconds: buffer()?.ahead ?? 0, requiredSeconds: minimum(), reserveTargetSeconds: duration,
      refills, stalls, stalledSeconds: (stalledMs + (stallStarted === null ? 0 : Math.max(0, now() - stallStarted))) / 1000,
      playbackRate: rate,
    };
  }
  function publish(force = false) {
    if (disposed || (!force && now() - lastSampleAt < 1000)) return;
    lastSampleAt = now();
    onSnapshot(snapshot());
  }
  function finishStall() {
    if (stallStarted !== null) {
      stalledMs += Math.max(0, now() - stallStarted);
      stallStarted = null;
    }
  }
  function regulate() {
    if (disposed || phase !== "playing" || video.paused || video.seeking) return;
    const ahead = buffer()?.ahead ?? 0;
    // Hysteretic slowdown preserves headroom without a deliberate pause.
    // Reserve is a target, not a guarantee under arbitrary network loss.
    if (ahead < duration * 1.25) setRate(0.95);
    else if (ahead >= duration * 2) setRate(1);
  }
  function playing() {
    if (disposed || phase === "playing") return;
    phase = "playing";
    stableSince = now();
    finishStall();
    onTapRequired(false);
    onBuffering(false);
    regulate();
    publish(true);
  }
  function pump() {
    if (disposed || liveRecoveryHeld || hidden()) return false;
    if (phase === "playing") { regulate(); publish(); return false; }
    publish();
    if (pending || blocked || video.seeking) return false;
    const current = buffer();
    if (!enough(current)) {
      // A paused playhead cannot cross a missing segment by itself. Move
      // forward only after an underrun, and only to a separate range that
      // already meets the complete adaptive reserve on its own. The seeked
      // event must pass the normal gate again before play() can run.
      if (recoverDisjointRefill && phase === "refilling" && video.paused) {
        try {
          const ranges = video.buffered;
          const after = current?.end ?? video.currentTime;
          for (let i = ranges.length - 1; i >= 0; i--) {
            const start = ranges.start(i);
            const end = ranges.end(i);
            if (start > after + 0.05 && Number.isFinite(end) && end - start >= minimum()) {
              video.currentTime = end - minimum();
              break;
            }
          }
        } catch { /* MediaSource detached during teardown. */ }
      }
      return false;
    }
    if (video.readyState < 2) return false;
    if (!ready) {
      ready = true;
      onReady();
    }
    const attempt = ++epoch;
    pending = true;
    // Invoke synchronously, so a user's tap still carries activation.
    let promise;
    try { promise = video.play(); } catch (error) { promise = Promise.reject(error); }
    Promise.resolve(promise).then(() => {
      if (disposed || attempt !== epoch) return;
      pending = false;
      playing();
    }, (error) => {
      if (disposed || attempt !== epoch) return;
      pending = false;
      if (error?.name !== "AbortError") {
        blocked = true;
        onTapRequired(true);
      }
    });
    return true;
  }
  function rearm() {
    if (disposed) return;
    epoch++;
    pending = false;
    blocked = false;
    stableSince = null;
    phase = ready ? "refilling" : "priming";
    video.pause();
    setRate(1);
    onTapRequired(false);
    if (ready) onBuffering(true);
    publish(true);
  }
  function waiting() {
    if (disposed || hidden() || liveRecoveryHeld || phase !== "playing" || video.paused || video.seeking) return;
    if (stallStarted === null) {
      stalls++;
      stallStarted = now();
      stableSince = null;
    }
    onBuffering(true);
    publish(true);
    if ((buffer()?.ahead ?? 0) >= duration - 0.05) return;
    refills++;
    segments = Math.min(3, segments + 0.5);
    rearm();
  }
  function tick() {
    if (disposed || hidden() || liveRecoveryHeld) return;
    if (phase === "playing") {
      regulate();
      if (stableSince !== null && now() - stableSince >= 30_000 && (buffer()?.ahead ?? 0) >= duration) {
        segments = Math.max(2, segments - 0.5);
        stableSince = now();
      }
      publish();
    } else {
      pump();
    }
    observeVisibleProgress();
  }
  function onPlaying() {
    if (disposed) return;
    if (liveRecoveryHeld) { video.pause(); return; }
    // The gate owns autoplay. If an external caller attempts premature playback,
    // pause it rather than silently bypassing the minimum reserve.
    if (phase !== "playing" && !pending) {
      video.pause();
      pump();
      return;
    }
    if (stallStarted !== null) {
      finishStall();
      stableSince = now();
      publish(true);
    }
    playing();
    onBuffering(false);
  }
  // Keep a healthy short switch warm. After a stalled background interval,
  // seek from a fresh aligned live playlist, not from the old buffer.
  function bindLiveVisibility(hls, doc, levelUpdatedEvent, { onFailure = () => {}, schedule = (fn, ms) => setTimeout(fn, ms), cancel = (id) => clearTimeout(id) } = {}) {
    detachVisibility();
    visibilityDocument = doc;
    let hiddenAt = null;
    let hiddenPosition = null;
    let timer = null;
    let stage = null;
    let progressFrom = null;
    let interrupted = false;

    const clear = () => {
      if (timer !== null) cancel(timer);
      timer = null;
    };
    const resetWatch = () => {
      clear();
      stage = null;
      progressFrom = null;
    };
    const arm = (fn, ms) => {
      clear();
      timer = schedule(() => {
        timer = null;
        if (!disposed && !hidden()) fn();
      }, ms);
    };
    const fail = () => {
      if (disposed || hidden() || stage === null) return;
      resetWatch();
      liveRecoveryHeld = false;
      // An explicit autoplay refusal needs the existing user gesture, not
      // repeated player replacement.
      if (blocked) return;
      rearm();
      onFailure();
    };
    const beginRecovery = () => {
      if (disposed || hidden()) return;
      if (blocked) { resetWatch(); return; }
      stage = "playlist";
      progressFrom = null;
      liveRecoveryHeld = true;
      rearm();
      arm(fail, 8_000);
      try {
        hls.stopLoad();
        hls.startLoad(-1);
      } catch { fail(); }
    };
    observeVisibleProgress = () => {
      if ((stage !== "warm" && stage !== "playback") ||
          hidden() || video.paused || video.seeking || video.readyState < 2 ||
          phase !== "playing" || !Number.isFinite(progressFrom)) return;
      // A playlist update, a seek, and a resolved play() promise are not
      // proof that the media clock actually resumed.
      if (video.currentTime > progressFrom + 0.15) resetWatch();
    };
    const onLevel = (_event, data) => {
      if (disposed || hidden() || stage !== "playlist" || !liveRecoveryHeld) return;
      const details = data?.details;
      const fragments = details?.fragments;
      if (!details?.live || !Array.isArray(fragments) || !fragments.length) return;
      const first = fragments[0]?.start;
      const last = fragments[fragments.length - 1];
      const edge = last?.start + last?.duration;
      if (!Number.isFinite(first) || !Number.isFinite(edge) || edge - first < minimum() - 0.05) return;
      const sync = Number.isFinite(hls.liveSyncPosition) ? hls.liveSyncPosition : edge - minimum();
      const target = Math.max(first, Math.min(sync, edge - minimum()));
      if (!Number.isFinite(target) || target < 0) return;
      try { if (Math.abs(video.currentTime - target) > 0.05) video.currentTime = target; }
      catch { return; }
      stage = "playback";
      progressFrom = target;
      liveRecoveryHeld = false;
      // Keep a bounded recovery deadline until actual playback advances.
      // Do not clear it merely because a live playlist arrived.
      arm(fail, 5_000);
      pump();
    };
    const onVisibility = () => {
      if (disposed) return;
      if (hidden()) {
        hiddenAt = now();
        hiddenPosition = video.currentTime;
        interrupted = stage === "playlist" || stage === "playback";
        resetWatch();
        finishStall();
        return;
      }
      if (hiddenAt === null) return;
      const elapsed = Math.max(0, (now() - hiddenAt) / 1000);
      const advanced = Number.isFinite(hiddenPosition) ? Math.max(0, video.currentTime - hiddenPosition) : 0;
      hiddenAt = null;
      hiddenPosition = null;
      const latency = hls.latency;
      const behind = Number.isFinite(latency) && latency > Math.max(6, duration * 3) + duration;
      const stalledInBackground = elapsed >= duration && elapsed - advanced >= duration;
      const needsRecovery = interrupted || liveRecoveryHeld || behind || stalledInBackground ||
        video.paused || video.seeking || video.readyState < 2 ||
        phase !== "playing" || (buffer()?.ahead ?? 0) < 0.2;
      interrupted = false;
      if (blocked) return;
      if (!ready && !liveRecoveryHeld) { pump(); return; }
      if (needsRecovery) {
        beginRecovery();
      } else {
        // A healthy-looking warm switch can still stall immediately after
        // becoming visible. Verify progress without restarting a healthy
        // player or spending its reserve.
        stage = "warm";
        progressFrom = video.currentTime;
        arm(beginRecovery, 3_000);
        pump();
      }
    };
    doc.addEventListener("visibilitychange", onVisibility);
    hls.on(levelUpdatedEvent, onLevel);
    if (hidden()) onVisibility();
    detachVisibility = () => {
      resetWatch();
      doc.removeEventListener("visibilitychange", onVisibility);
      hls.off(levelUpdatedEvent, onLevel);
      observeVisibleProgress = () => {};
      visibilityDocument = null;
      liveRecoveryHeld = false;
    };
  }
  const listeners = { progress: pump, loadeddata: pump, canplay: pump, seeked: pump, timeupdate: tick, waiting, playing: onPlaying };
  video.autoplay = false;
  for (const [event, handler] of Object.entries(listeners)) video.addEventListener(event, handler);
  return {
    pump,
    rearm,
    bindLiveVisibility,
    setTargetDuration(value) {
      if (Number.isFinite(value) && value >= 0.25 && value <= 10) duration = value;
      pump();
    },
    playFromGesture() {
      if (disposed) return false;
      blocked = false;
      return pump();
    },
    catchUp(livePosition) {
      if (disposed || hidden() || liveRecoveryHeld || phase !== "playing" || video.paused || video.seeking || !Number.isFinite(livePosition)) return false;
      if (livePosition - video.currentTime <= Math.max(6, duration * 3)) return false;
      const range = buffer();
      if (!range) return false;
      const target = Math.min(livePosition, range.end - minimum());
      if (target <= video.currentTime + 1) return false;
      video.currentTime = target;
      return true;
    },
    snapshot,
    dispose() {
      if (disposed) return;
      disposed = true;
      detachVisibility();
      epoch++;
      setRate(1);
      for (const [event, handler] of Object.entries(listeners)) video.removeEventListener(event, handler);
    },
  };
}

/** Presentation only. HLS live-edge estimate is not capture-to-screen delay.
 * Never coerce missing readings to zero or use these colors to drive recovery.
 * Thresholds use the displayed tenth of a second so the label and color agree.
 */
export function livestreamLatencyStatus(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) {
    return { text: "Måler forsinkelse …", severity: "neutral", color: "#94a3b8" };
  }
  const tenths = Math.round(seconds * 10);
  const text = `${(tenths / 10).toFixed(1).replace(".", ",")} sek. forsinkelse`;
  if (tenths <= 70) return { text, severity: "success", color: "#4ade80" };
  if (tenths <= 100) return { text, severity: "warning", color: "#facc15" };
  if (tenths <= 150) return { text, severity: "elevated", color: "#fb923c" };
  return { text, severity: "error", color: "#f87171" };
}

/**
 * One immutable viewer identity per active browser lease. Short visibility
 * changes keep the lease; actual leave permanently retires that identity.
 * Old requests cannot publish data into a newer lease. The server independently
 * fences terminal identities, including leave-before-first-heartbeat.
 */
export function createLivestreamViewerLease({leave, lateSource, makeId = () =>
  "cf-viewer-v2-" + Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, "0")).join("")}) {
  let active = null;
  const bestEffortLeave = (id, source) => {
    try { void Promise.resolve(leave(id, source)).catch(() => {}); } catch {}
  };
  return {
    activate() {
      if (!active) active = {id: makeId(), inFlight: false, revision: 0};
      return active.id;
    },
    retire(source) {
      if (!active) return;
      const retired = active;
      active = null;
      bestEffortLeave(retired.id, source);
    },
    async heartbeat(request, onResult, onError, {replace = false} = {}) {
      const owned = active;
      if (!owned || (owned.inFlight && !replace)) return false;
      const revision = ++owned.revision;
      owned.inFlight = true;
      try {
        const payload = await request(owned.id);
        if (active !== owned) {
          bestEffortLeave(owned.id, lateSource);
          return false;
        }
        if (revision !== owned.revision) return false;
        if (payload?.viewer_id !== owned.id) throw new Error("Livestream-viewer svarer ikke til sessionen.");
        onResult(payload);
        return true;
      } catch (error) {
        if (active !== owned) {
          bestEffortLeave(owned.id, lateSource);
          return false;
        }
        if (revision !== owned.revision) return false;
        onError(error);
        return false;
      } finally {
        if (revision === owned.revision) owned.inFlight = false;
      }
    },
  };
}


export const DESKTOP_LIVESTREAM_MAX_MS = 180_000;
export const DESKTOP_LIVESTREAM_HIDDEN_MS = 30_000;

const randomViewerPart = () => Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)),
  byte => byte.toString(16).padStart(2, "0")).join("");

// A viewing period is independent of the player and its individual leases.
// A hidden pause retires a lease, not the original three-minute deadline.
export function createDesktopLivestreamSession({now = Date.now, makeId = randomViewerPart} = {}) {
  let deadline = null, hiddenAt = null, lastVisible = null, group = null;
  let issued = 0, active = false, expired = false, revision = 0, presenceRevision = 0;
  function begin(at) {
    deadline = at + DESKTOP_LIVESTREAM_MAX_MS;
    group = makeId();
    issued = 0;
    expired = false;
  }
  function canView(expectedRevision = revision) {
    const at = now();
    return active && expectedRevision === revision && deadline !== null && at < deadline &&
      (hiddenAt === null || at - hiddenAt < DESKTOP_LIVESTREAM_HIDDEN_MS);
  }
  function sync(visible, eligible) {
    const at = now();
    if (lastVisible !== visible) {
      lastVisible = visible;
      presenceRevision++;
      if (!visible) hiddenAt = at;
    }
    const hiddenElapsed = hiddenAt !== null && at - hiddenAt >= DESKTOP_LIVESTREAM_HIDDEN_MS;
    if (deadline === null && visible && eligible) begin(at);
    let retire = null;
    if (deadline !== null && at >= deadline && !expired) {
      expired = true;
      active = false;
      retire = "desktop_absolute_timeout";
      revision++;
    } else if (!expired) {
      if (active && (hiddenElapsed || !eligible)) {
        retire = hiddenElapsed ? "desktop_hidden_timeout" : "desktop_inactive";
        active = false;
        revision++;
      }
      active = Boolean(deadline !== null && eligible && (visible || active) &&
        (visible || !hiddenElapsed));
    }
    if (visible) hiddenAt = null;
    const nextAt = deadline === null || expired ? null :
      active && hiddenAt !== null ? Math.min(deadline, hiddenAt + DESKTOP_LIVESTREAM_HIDDEN_MS) : deadline;
    return {active, expired, revision, retire, nextAt};
  }
  return {
    sync, canView,
    restart(visible, eligible) {
      if (!expired || !visible || !eligible) return false;
      begin(now());
      hiddenAt = null;
      active = true;
      revision++;
      return true;
    },
    viewerId() {
      if (!canView()) throw new Error("Desktop Livestream viewing period expired");
      const suffix = issued++ === 0 ? group : makeId();
      return "cf-viewer-v3-" + group + "-" + suffix;
    },
    presenceSource() {
      return "desktop_" + (lastVisible ? "visible" : "hidden") + ":" + presenceRevision;
    },
  };
}

// A single in-memory canvas, sampled only when retiring/replacing a player.
// No image serialization, network request, storage or continuous pixel reads.
export function rememberLivestreamFrame(video, previous = null, documentRef = document) {
  const width = video?.videoWidth, height = video?.videoHeight;
  if (!video || video.readyState < 2 || !Number.isInteger(width) || !Number.isInteger(height) ||
      width < 16 || height < 16 || width > 16384 || height > 16384) return previous;
  try {
    const scale = Math.min(1, 1920 / Math.max(width, height));
    const canvas = documentRef.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const context = canvas.getContext("2d");
    if (!context) return previous;
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas;
  } catch { return previous; }
}


// Preserve the native decoded aspect, even if the bounded canvas is scaled
// and rounded. Only a successful new capture can replace an older frame.
export function rememberDesktopLivestreamPresentation(video, previous = null, documentRef = document) {
  const frame = rememberLivestreamFrame(video, previous?.frame ?? null, documentRef);
  if (!frame || frame === previous?.frame) return previous;
  return {frame, aspectRatio: `${video.videoWidth} / ${video.videoHeight}`};
}
