import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  IconButton,
  Paper,
  Stack,
  TextField,
  MenuItem,
  Tooltip,
  Typography,
  useMediaQuery,
} from "@mui/material";
import FullscreenIcon from "@mui/icons-material/Fullscreen";
import GridViewIcon from "@mui/icons-material/GridView";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import { Link } from "react-router-dom";
import { apiUrl, authHeaders, authenticatedFetch, getAuthSessionSignal, getControlRoomClients, getOrganizations } from "../../api";
import { compactDarkChipSx } from "../../utils/chipStyles";
import AdminRefreshButton from "../../components/AdminRefreshButton";
import { clientMatchesSearch, clientPresenceState, organizationNamesById, sortLivestreamClients } from "../../utils/clientSearchSort.mjs";
import { MOBILE_LIVESTREAM_DURATIONS } from "../../utils/mobileLivestreamTiming.mjs";
import { isPlayableHlsHealth } from "../../utils/livestreamHealth.mjs";
import { useMobileLivestreamSession } from "../../utils/useMobileLivestreamSession";
import { createLivestreamViewerLease, createHlsReserveController, hlsHttpTransportLabel, livestreamLatencyStatus, rememberLivestreamFrame } from "../clientdetailspage/livestreamBrowserTiming.mjs";
import useDesktopLivestreamSession from "../clientdetailspage/useDesktopLivestreamSession.js";
import DesktopLivestreamRestartOverlay from "../clientdetailspage/DesktopLivestreamRestartOverlay.jsx";
import LivestreamFullscreenViewport from "../clientdetailspage/LivestreamFullscreenViewport.jsx";
import { bindLivestreamFrameObservation, LIVE_FRAME_MAX_AGE_MS } from "../clientdetailspage/livestreamFrameObservation.mjs";
import { toggleLivestreamFullscreen } from "../clientdetailspage/livestreamViewport.mjs";
import { createHlsGenerationObserver, createPilotTransport, generationFromHeartbeat, pilotGenerationFromHeartbeat } from "../clientdetailspage/livestreamPilotTransport.mjs";

const VIEWER_HEARTBEAT_MS = 25_000;
const PAGE_HIDDEN_WARM_GRACE_MS = 30_000;
const HEALTH_STARTUP_POLL_MS = 2_000;
const HEALTH_STARTUP_WARNING_MS = 15_000;

function isRequestTimeout(error) {
  return error?.name === "TimeoutError" || /signal.*timed out|timeout/i.test(String(error?.message || ""));
}

async function sendViewerLeave(clientId, viewerId, source = "livestream_wall_leave") {
  if (!clientId || !viewerId) return;
  try {
    await fetch(`${apiUrl}/api/livestream-v2/hls/${encodeURIComponent(clientId)}/viewer-leave`, {
      method: "POST",
      credentials: "include",
      keepalive: true,
      headers: {
        ...authHeaders(),
        "Content-Type": "application/json",
        accept: "application/json",
      },
      body: JSON.stringify({ viewer_id: viewerId, source }),
    });
  } catch {
    // Best effort: backend lease remains the crash/reload recovery path.
  }
}

function LivestreamTile({ client, pageMediaActive, inventoryValid }) {
  const rootRef = useRef(null);
  const previewRef = useRef(null);
  const videoRef = useRef(null);
  const hlsRef = useRef(null);
  const transportControllerRef = useRef(null);
  const wssActiveRef = useRef(false);
  const hlsReserveRef = useRef(null);
  const heartbeatTimerRef = useRef(null);
  const healthTimerRef = useRef(null);
  const leaseRef = useRef(null);
  const desktopRetireRef = useRef(null);
  const lastDesktopFrameRef = useRef(null);
  const mediaCapabilityRef = useRef("");
  const isTouchHandset = useMediaQuery("(hover: none) and (pointer: coarse) and (max-width: 1023.95px)");
  const mobileSession = useMobileLivestreamSession(isTouchHandset);
  const mobileViewerActive = !isTouchHandset || mobileSession.isActive;

  const [intersecting, setIntersecting] = useState(false);
  const [state, setState] = useState("idle");
  const [message, setMessage] = useState("");
  const [activeViewers, setActiveViewers] = useState(null);
  const [latencySeconds, setLatencySeconds] = useState(null);
  const [mediaTransport, setMediaTransport] = useState(null);
  const [videoResolution, setVideoResolution] = useState(null);
  const [frameObservation, setFrameObservation] = useState(null);
  const frameObserverRef = useRef(null);
  const [needsTapToPlay, setNeedsTapToPlay] = useState(false);

  const presence = inventoryValid ? clientPresenceState(client) : "unknown";
  const clientOnline = presence === "online";
  const desktop = useDesktopLivestreamSession(!isTouchHandset,client.id,
    Boolean(intersecting && clientOnline && inventoryValid),reason => desktopRetireRef.current?.(reason));
  const shouldRun = Boolean(pageMediaActive && intersecting && clientOnline && mobileViewerActive &&
    (isTouchHandset || desktop.active));

  useEffect(() => {
    setFrameObservation(null);
    const video = videoRef.current;
    if (!shouldRun || !video) return undefined;
    const observer = bindLivestreamFrameObservation(video, {
      documentRef: document, maxFrameAgeMs: LIVE_FRAME_MAX_AGE_MS,
      onObservation: setFrameObservation,
    });
    frameObserverRef.current = observer;
    return () => {
      observer.dispose();
      if (frameObserverRef.current === observer) frameObserverRef.current = null;
    };
  }, [shouldRun, client.id]);

  const updateVideoResolution = useCallback(() => {
    const video = videoRef.current;
    const width = video?.videoWidth;
    const height = video?.videoHeight;
    setVideoResolution(Number.isInteger(width) && width > 0 && Number.isInteger(height) && height > 0
      ? width + " × " + height : null);
  }, []);

  const updateLatency = useCallback(() => {
    if (wssActiveRef.current) return;
    const video = videoRef.current;
    let measured = hlsRef.current?.latency;
    if ((!Number.isFinite(measured) || measured < 0) && video?.seekable?.length) {
      try {
        measured = Math.max(0, Number(video.seekable.end(video.seekable.length - 1)) - Number(video.currentTime));
      } catch {
        measured = Number.NaN;
      }
    }
    setLatencySeconds(Number.isFinite(measured) && measured >= 0 ? measured : null);
  }, []);

  const handleFullscreen = useCallback(async () => {
    try {
      if (!await toggleLivestreamFullscreen(previewRef.current,videoRef.current))
        throw new Error("fullscreen-unavailable");
    } catch {
      setMessage("Browseren kunne ikke åbne preview i fuld skærm.");
    }
  }, []);

  const destroyPlayer = useCallback(() => {
    if (!isTouchHandset) lastDesktopFrameRef.current = rememberLivestreamFrame(videoRef.current,lastDesktopFrameRef.current);
    frameObserverRef.current?.reset();
    setFrameObservation(null);
    transportControllerRef.current?.dispose();
    transportControllerRef.current = null;
    wssActiveRef.current = false;
    hlsReserveRef.current?.dispose();
    hlsReserveRef.current = null;
    if (hlsRef.current) {
      try { hlsRef.current.destroy(); } catch {}
      hlsRef.current = null;
    }
    setLatencySeconds(null);
    setMediaTransport(null);
    setVideoResolution(null);
    setNeedsTapToPlay(false);
    const video = videoRef.current;
    if (video) {
      try {
        video.pause();
        video.removeAttribute("src");
        video.load();
      } catch {}
    }
  }, [isTouchHandset]);

  const stopLocalWork = useCallback((leave = true) => {
    if (heartbeatTimerRef.current) {
      window.clearInterval(heartbeatTimerRef.current);
      heartbeatTimerRef.current = null;
    }
    if (healthTimerRef.current) {
      window.clearTimeout(healthTimerRef.current);
      healthTimerRef.current = null;
    }
    destroyPlayer();
    mediaCapabilityRef.current = "";
    setActiveViewers(null);
    if (leave && leaseRef.current) {
      const owned = leaseRef.current;
      leaseRef.current = null;
      owned.retire("livestream_wall_inactive");
    }
  }, [destroyPlayer]);

  desktopRetireRef.current = reason => {
    leaseRef.current?.retire(reason);
    stopLocalWork(false);
  };
  const restartDesktop = () => {
    if (desktop.restart()) lastDesktopFrameRef.current = null;
  };

  useEffect(() => {
    const node = rootRef.current;
    if (!node || typeof IntersectionObserver === "undefined") {
      // Do not activate every stream when viewport observation is unavailable.
      setIntersecting(false);
      return undefined;
    }
    const observer = new IntersectionObserver(
      (entries) => setIntersecting(entries.some((entry) => entry.isIntersecting && entry.intersectionRatio > 0)),
      { root: null, rootMargin: "240px 0px", threshold: 0.01 },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!shouldRun) {
      stopLocalWork(true);
      setState(presence === "unknown" ? "unknown" : clientOnline ? "paused" : "offline");
      setMessage(presence === "unknown" ? "Klientstatus ikke verificeret." : !clientOnline ? "Klienten er offline." : !mobileViewerActive ? "Tryk Start for et tidsbegrænset mobil-preview." : "Preview er sat på pause uden for visningen.");
      return undefined;
    }

    let cancelled = false;
    let mediaReady = false;
    let startupWarned = false;
    let generation = null;
    let observedGeneration = null;
    let manifestGenerationSeen = false;
    let healthInFlight = false;
    const startupWarning = window.setTimeout(() => {
      if (!cancelled && !mediaReady) {
        startupWarned = true;
        setMessage("Ingen livestream-video efter 15 sekunder – undersøger fortsat streamen automatisk …");
      }
    }, HEALTH_STARTUP_WARNING_MS);
    const lease = createLivestreamViewerLease({
      leave: (id, source) => sendViewerLeave(client.id, id, source),
      lateSource: "livestream_wall_late_heartbeat",
      ...(!isTouchHandset ? {makeId:desktop.viewerId} : {}),
    });
    leaseRef.current = lease;
    const sessionViewerId = lease.activate();
    setState("starting");
    setMessage("Starter preview …");

    const startPlayer = () => {
      if (cancelled || transportControllerRef.current) return;
      const video = videoRef.current;
      if (!video) return;
      const startHls = (callbacks = {}) => {
      let cancelled = false;
      let activeHls = null;
      let reserve = null;
      let httpTransport = null;
      manifestGenerationSeen = false;
      const observeManifestGeneration = createHlsGenerationObserver({
        onObserved: () => { if (!cancelled) manifestGenerationSeen = true; },
        onChange: () => queueMicrotask(() => {
          if (cancelled || generation) return;
          destroyPlayer();
          mediaReady = false;
          setState("starting");
          setMessage("Tilpasser livestream …");
          startPlayer();
        }),
      });
      let reportedPlayable = false;
      let nativeHls = false;
      const reportPlayable = () => queueMicrotask(() => {
        if (cancelled || reportedPlayable || video.paused || video.readyState < 2) return;
        reportedPlayable = true;
        if (nativeHls) {
          mediaReady = true;
          window.clearTimeout(startupWarning);
          setState("live");
          setMessage("");
        }
        setMediaTransport(httpTransport);
        callbacks.onHttpTransport?.(httpTransport);
        callbacks.onPlayable?.();
      });
      video.addEventListener("playing", reportPlayable);
      const initialise = async () => {
      try {
        const { default: Hls } = await import("hls.js");
        if (cancelled) return;
        const hlsUrl = `${apiUrl}/hls/${client.id}/index.m3u8?_wall=${Date.now()}`;
        httpTransport = hlsHttpTransportLabel(hlsUrl, window.location.href);
        if (Hls.isSupported()) {
          const hls = new Hls({
            enableWorker: true,
            lowLatencyMode: false,
            liveSyncDurationCount: 3,
            initialLiveManifestSize: 3,
            maxLiveSyncPlaybackRate: 1,
            maxBufferLength: 12,
            maxMaxBufferLength: 32,
            backBufferLength: 8,
            xhrSetup: (xhr) => {
              const token = mediaCapabilityRef.current;
              if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);
              xhr.addEventListener("load", () => {
                if (!cancelled) observeManifestGeneration(xhr);
              }, { once: true });
            },
          });
          activeHls = hls;
          hlsRef.current = hls;
          reserve = createHlsReserveController(video, {
            onReady: () => {
              if (cancelled) return;
              mediaReady = true;
              window.clearTimeout(startupWarning);
              setState("live");
              setMessage("");
            },
            onBuffering: (value) => {
              if (cancelled) return;
              setState(value ? "starting" : "live");
              setMessage(value ? "Genopbygger videobuffer …" : "");
            },
            onTapRequired: (value) => { if (!cancelled) setNeedsTapToPlay(value); },
          });
          hlsReserveRef.current = reserve;
          reserve.bindLiveVisibility(hls, document, Hls.Events.LEVEL_UPDATED, {
            onFailure: () => {
              if (cancelled) return;
              if (generation) { hls.loadSource(hlsUrl); return; }
              // Rebuild only the local HLS player; preserve viewer heartbeat,
              // capability and backend generation.
              destroyPlayer();
              mediaReady = false;
              setState("starting");
              setMessage("Genindlæser HLS-afspiller …");
              startPlayer();
            },
          });
          hls.on(Hls.Events.BUFFER_APPENDED, () => reserve.pump());
          hls.on(Hls.Events.MEDIA_ATTACHED, () => hls.loadSource(hlsUrl));
          hls.on(Hls.Events.MANIFEST_PARSED, () => reserve.pump());
          hls.on(Hls.Events.LEVEL_LOADED, (_event, data) => {
            reserve.setTargetDuration(data?.details?.targetduration);
            reserve.catchUp(hls.liveSyncPosition);
          });
          hls.attachMedia(video);
          hls.on(Hls.Events.FRAG_CHANGED, () => {
            if (!cancelled) updateLatency();
          });
          hls.on(Hls.Events.LEVEL_UPDATED, () => {
            if (!cancelled) updateLatency();
          });
          hls.on(Hls.Events.ERROR, (_event, data) => {
            if (!data?.fatal || cancelled) return;
            if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
              try { reserve.rearm(); hls.recoverMediaError(); } catch {}
              return;
            }
            setState("starting");
            setMessage(startupWarned
              ? "Streamen er endnu ikke klar – kontroller skærmoptagelsen på klienten."
              : "Venter på friske segmenter …");
          });
          return;
        }

        if (video.canPlayType("application/vnd.apple.mpegurl")) {
          nativeHls = true;
          video.crossOrigin = "use-credentials";
          video.src = hlsUrl;
          video.muted = true;
          video.autoplay = true;
          video.playsInline = true;
          video.play().then(() => { if (!cancelled) setNeedsTapToPlay(false); }).catch(() => { if (!cancelled) setNeedsTapToPlay(true); });
          return;
        }

        setState("error");
        setMessage("Browseren understøtter ikke HLS-preview.");
      } catch {
        if (!cancelled) {
          setState("error");
          setMessage("Kunne ikke indlæse HLS-preview.");
        }
      }
      };
      void initialise();
      return { dispose() {
        if (cancelled) return;
        cancelled = true;
        video.removeEventListener("playing", reportPlayable);
        reserve?.dispose();
        if (hlsReserveRef.current === reserve) hlsReserveRef.current = null;
        if (activeHls) {
          try { activeHls.destroy(); } catch {}
          if (hlsRef.current === activeHls) hlsRef.current = null;
        }
        try { video.pause(); video.removeAttribute("src"); video.load(); } catch {}
        setLatencySeconds(null);
        setMediaTransport(null);
      } };
      };

      transportControllerRef.current = generation && !isTouchHandset
        ? createPilotTransport(video, {
            apiUrl, clientId: client.id, generation, viewerId: sessionViewerId,
            authenticatedFetch, authHeaders, getAuthSessionSignal, startHls,
            onTransport: label => {
              wssActiveRef.current = label === "WSS";
              setMediaTransport(label);
              if (label === null) {
                mediaReady = false;
                setLatencySeconds(null);
                setState("starting");
              }
            },
            onWssPlayable: () => {
              mediaReady = true;
              window.clearTimeout(startupWarning);
              setState("live");
              setMessage("");
              setNeedsTapToPlay(false);
              setLatencySeconds(null);
            },
            onFailure: () => { setState("error"); setMessage("Kunne ikke genetablere preview."); },
          })
        : startHls();
    };

    const checkHealthUntilReady = async () => {
      healthTimerRef.current = null;
      if (cancelled || healthInFlight || transportControllerRef.current || !mediaCapabilityRef.current) return;
      healthInFlight = true;
      try {
        const resp = await fetch(`${apiUrl}/api/hls-cap/${client.id}/health`, {
          credentials: "omit",
          headers: { Authorization: `Bearer ${mediaCapabilityRef.current}` },
          signal: AbortSignal.any([getAuthSessionSignal(), AbortSignal.timeout(6000)]),
        });
        if (resp.ok) {
          const health = await resp.json();
          if (isPlayableHlsHealth(health)) {
            await startPlayer();
            return;
          }
        }
      } catch {} finally { healthInFlight = false; }
      if (!cancelled && !transportControllerRef.current) {
        healthTimerRef.current = window.setTimeout(checkHealthUntilReady, HEALTH_STARTUP_POLL_MS);
      }
    };

    const desktopCurrent = () => isTouchHandset || desktop.canView(desktop.revision);
    const heartbeat = async (transition = false) => {
      if (cancelled || !desktopCurrent() ||
          (!isTouchHandset && document.visibilityState === "hidden" && !transition)) return;
      return lease.heartbeat(async viewerId => {
        const resp = await authenticatedFetch(`${apiUrl}/api/livestream-v2/hls/${encodeURIComponent(client.id)}/viewer-heartbeat`, {
          method: "POST",
          credentials: "include",
          headers: {
            ...authHeaders(),
            "Content-Type": "application/json",
            accept: "application/json",
          },
          body: JSON.stringify({
            viewer_id: viewerId,
            source: isTouchHandset ? "superadmin_livestream_wall" : desktop.presenceSource(),
          }),
          signal: AbortSignal.timeout(8000),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        return resp.json();
      }, payload => {
        if (!desktopCurrent()) return;
        if (payload?.media_capability) {
          mediaCapabilityRef.current = String(payload.media_capability);
        }
        const viewers = payload?.active_viewers;
        setActiveViewers(Number.isSafeInteger(viewers) && viewers >= 0 ? viewers : null);
        const nextGeneration = pilotGenerationFromHeartbeat(payload);
        const nextObservedGeneration = generationFromHeartbeat(payload);
        const generationChanged = generation !== nextGeneration ||
          (!manifestGenerationSeen && observedGeneration !== nextObservedGeneration);
        observedGeneration = nextObservedGeneration;
        if (generationChanged) {
          generation = nextGeneration;
          destroyPlayer();
          mediaReady = false;
          setState("starting");
        }
        if (!transportControllerRef.current && !healthTimerRef.current && !healthInFlight) {
          void checkHealthUntilReady();
        }
      }, error => {
        if (!desktopCurrent()) return;
        if (isRequestTimeout(error)) {
          setState((current) => (current === "live" ? current : "starting"));
          setMessage("Livestream-kontakt er forsinket — prøver igen automatisk …");
        } else {
          setState("error");
          setMessage(error?.message || "Kunne ikke registrere livestream-viewer.");
        }
      }, {replace:transition && !isTouchHandset});
    };

    void heartbeat();
    heartbeatTimerRef.current = window.setInterval(heartbeat, VIEWER_HEARTBEAT_MS);
    const onVisibility = () => { if (!isTouchHandset) void heartbeat(true); };
    document.addEventListener("visibilitychange",onVisibility);

    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange",onVisibility);
      window.clearTimeout(startupWarning);
      // The retiring effect may not close a replacement effect's viewer.
      lease.retire("livestream_wall_inactive");
      if (leaseRef.current === lease) {
        leaseRef.current = null;
        stopLocalWork(false);
      }
    };
  }, [client.id, clientOnline, presence, shouldRun, mobileViewerActive, isTouchHandset, stopLocalWork, updateLatency, destroyPlayer,
    desktop.revision, desktop.canView, desktop.viewerId, desktop.presenceSource]);

  useEffect(() => () => stopLocalWork(true), [stopLocalWork]);

  const visibleState = presence === "unknown" ? "unknown" : presence === "offline" ? "offline" : state === "live" && !shouldRun ? "paused" : state;
  const currentFrames = shouldRun && frameObservation?.progressed === true;
  const latencyStatus = livestreamLatencyStatus(visibleState === "live" && shouldRun && currentFrames ? latencySeconds : null);
  const statusLabel = visibleState === "live" ? (currentFrames ? latencyStatus.text : "Afventer aktuelle videobilleder")
    : visibleState === "unknown" ? "Ukendt" : visibleState === "offline" ? "Offline"
    : visibleState === "error" ? "Fejl" : visibleState === "paused" ? "På pause" : "Klargør";
  const tone = visibleState === "live" ? (currentFrames ? latencyStatus.severity : "info")
    : visibleState === "error" ? "error" : ["unknown", "offline"].includes(visibleState) ? "neutral" : "info";
  const fullscreenStatus = {title: statusLabel, severity: tone, detail: visibleState === "live"
    ? (currentFrames ? [client.name, frameObservation.width + " × " + frameObservation.height].filter(Boolean).join(" · ") : "Billedfremdrift er ikke verificeret.")
    : message};
  const statusChipSx = tone === "elevated"
    ? compactDarkChipSx("neutral", { color: "#fb923c", bgcolor: "rgba(249,115,22,0.14)", borderColor: "rgba(251,146,60,0.45)" })
    : compactDarkChipSx(tone);

  return (
    <Paper
      ref={rootRef}
      elevation={0}
      sx={{
        overflow: "hidden",
        borderRadius: 2,
        background: "rgba(15,23,42,0.78)",
        border: "1px solid rgba(148,163,184,0.30)",
      }}
    >
      {isTouchHandset && (
        <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" alignItems="center" sx={{ px: 1.4, pt: 1.4 }}>
          <TextField
            select size="small" label="Varighed" value={mobileSession.durationSeconds}
            onChange={(event) => mobileSession.selectDuration(event.target.value)}
            disabled={mobileSession.isActive}
            sx={{ minWidth: 114 }}
          >
            {MOBILE_LIVESTREAM_DURATIONS.map((seconds) => (
              <MenuItem key={seconds} value={seconds}>{seconds} sek.</MenuItem>
            ))}
          </TextField>
          <Button
            variant="contained" size="medium" sx={{ minHeight: 44, textTransform: "none" }}
            disabled={!clientOnline && !mobileSession.isActive}
            onClick={mobileSession.isActive ? () => mobileSession.stop() : mobileSession.start}
            aria-label={mobileSession.isActive ? `Stop preview for ${client.name}` : `Start preview for ${client.name}`}
          >
            {mobileSession.isActive ? "Stop" : "Start"}
          </Button>
          <Typography variant="caption" color="text.secondary" aria-live="polite">
            {mobileSession.isActive
              ? `Stopper om ${mobileSession.remainingSeconds} sek.`
              : mobileSession.expired ? "Tiden er udløbet" : "Afspilning er stoppet"}
          </Typography>
        </Stack>
      )}
      <Box
        ref={previewRef}
        sx={{
          position: "relative",
          aspectRatio: "16 / 9",
          background: "#020617",
          "@media (hover: none) and (pointer: coarse) and (max-width: 1023.95px)": {
            width: "100%", minWidth: 0,
            maxHeight: "min(55dvh, 480px)",
          },
          "@media (orientation: landscape) and (hover: none) and (pointer: coarse) and (max-width: 1023.95px)": {
            maxHeight: "min(72dvh, 480px)",
          },
          "&:fullscreen": { width: "100vw", height: "100vh", maxHeight:"none", aspectRatio: "auto",
            overflow:"hidden", "& [data-livestream-fullscreen-trigger]":{display:"none"} },
          "&:-webkit-full-screen": { width: "100vw", height: "100vh", maxHeight:"none", aspectRatio: "auto",
            overflow:"hidden", "& [data-livestream-fullscreen-trigger]":{display:"none"} },
        }}
      >
        <LivestreamFullscreenViewport containerRef={previewRef} videoRef={videoRef}
          mediaKey={client.id} active={shouldRun} statusMeta={fullscreenStatus}>
        <video
          ref={videoRef}
          muted
          playsInline
          onPlaying={() => { setNeedsTapToPlay(false); updateVideoResolution(); }}
          onLoadedMetadata={updateVideoResolution}
          onResize={updateVideoResolution}
          onEmptied={() => setVideoResolution(null)}
          onTimeUpdate={updateLatency}
          style={{ width: "100%", height: "100%", display: "block", objectFit: "contain" }}
        />
        </LivestreamFullscreenViewport>
        {desktop.expired && <DesktopLivestreamRestartOverlay frame={lastDesktopFrameRef.current}
          onRestart={restartDesktop} disabled={!clientOnline || !inventoryValid}/>}
        {needsTapToPlay && shouldRun && !desktop.expired && (
          <Button
            variant="contained"
            onClick={() => {
              const video = videoRef.current;
              if (hlsReserveRef.current) hlsReserveRef.current.playFromGesture();
              else if (video) void video.play().then(() => setNeedsTapToPlay(false)).catch(() => {});
            }}
            sx={{
              position: "absolute", top: "50%", left: "50%", zIndex: 5,
              transform: "translate(-50%, -50%)", minHeight: 44,
              background: "rgba(15,23,42,0.94)", color: "white",
            }}
          >
            Afspil livestream
          </Button>
        )}
        <Tooltip title="Vis i fuld skærm">
          <IconButton
            aria-label={`Vis ${client.name || "livestream"} i fuld skærm`}
            onClick={() => void handleFullscreen()}
            data-livestream-fullscreen-trigger
            size="small"
            sx={{
              position: "absolute",
              top: 8,
              right: 8,
              zIndex: 3,
              color: "white",
              background: "rgba(2,6,23,0.62)",
              "&:hover": { background: "rgba(2,6,23,0.82)" },
            }}
          >
            <FullscreenIcon fontSize="small" />
          </IconButton>
        </Tooltip>
        {visibleState !== "live" && !desktop.expired && (
          <Stack
            spacing={1}
            sx={{
              position: "absolute",
              inset: 0,
              alignItems: "center",
              justifyContent: "center",
              p: 2,
              textAlign: "center",
              background: "rgba(2,6,23,0.58)",
            }}
          >
            {state === "starting" && <CircularProgress size={28} />}
            <Typography variant="body2" sx={{ color: "rgba(226,232,240,0.9)" }}>
              {presence === "unknown" ? "Klientstatus ikke verificeret." : presence === "offline" ? "Klienten er offline." : message || "Venter på livestream …"}
            </Typography>
          </Stack>
        )}
      </Box>

      <Stack spacing={1} sx={{ p: 1.4 }}>
        <Stack direction="row" spacing={1} sx={{ alignItems: "center", justifyContent: "space-between" }}>
          <Box sx={{ minWidth: 0 }}>
            <Typography sx={{ fontWeight: 900 }} noWrap>{client.name}</Typography>
            <Typography variant="caption" color="text.secondary" noWrap>
              {client.locality || "Ingen lokalitet"}
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.5} useFlexGap flexWrap="wrap" justifyContent="flex-end">
            {mediaTransport && shouldRun && <Chip size="small" label={mediaTransport === "WSS" ? "WSS" : `HLS · ${mediaTransport}`} sx={compactDarkChipSx("neutral")} />}
            <Chip
              size="small"
              label={statusLabel}
              sx={statusChipSx}
            />
          </Stack>
        </Stack>
        <Stack direction="row" spacing={1} sx={{ alignItems: "center", justifyContent: "space-between", minWidth: 0, flexWrap: "wrap" }}>
          <Typography variant="caption" color="text.secondary" sx={{ minWidth: 0, overflowWrap: "anywhere" }}>
            {[
              state === "live" && shouldRun && videoResolution ? videoResolution : "",
              shouldRun && activeViewers != null ? `${activeViewers} aktiv${activeViewers === 1 ? "" : "e"} seer${activeViewers === 1 ? "" : "e"}` : "",
            ].filter(Boolean).join(" · ")}
          </Typography>
          <Button
            component={Link}
            to={`/clients/${client.id}`}
            size="small"
            endIcon={<OpenInNewIcon fontSize="small" />}
            sx={{ textTransform: "none" }}
          >
            Control Room
          </Button>
        </Stack>
      </Stack>
    </Paper>
  );
}

export default function LivestreamOverview() {
  const [clients, setClients] = useState([]);
  const [organizations, setOrganizations] = useState([]);
  const [search, setSearch] = useState("");
  const [sortOrder, setSortOrder] = useState("online");
  const [presenceFilter, setPresenceFilter] = useState("all");
  const [page, setPage] = useState(0);
  const PAGE_SIZE = 12;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [organizationError, setOrganizationError] = useState("");
  const [organizationReload, setOrganizationReload] = useState(0);
  const [pageMediaActive, setPageMediaActive] = useState(document.visibilityState !== "hidden");
  const hiddenTimerRef = useRef(null);
  const inventoryRequest = useRef(null);
  const inventoryActive = useRef(false);
  const [inventoryValid, setInventoryValid] = useState(false);

  const load = useCallback(async () => {
    if (!inventoryActive.current || inventoryRequest.current) return;
    const request = new AbortController();
    inventoryRequest.current = request;
    setLoading(true);
    try {
      const data = await getControlRoomClients({ signal: request.signal });
      if (!inventoryActive.current || inventoryRequest.current !== request) return;
      if (!Array.isArray(data)) throw new Error("Klientoversigten kunne ikke verificeres");
      setClients(data.filter((client) => String(client.status || "").toLowerCase() === "approved"));
      setInventoryValid(true);
      setError("");
    } catch (err) {
      if (!inventoryActive.current || inventoryRequest.current !== request) return;
      setInventoryValid(false);
      setError(err?.message || "Kunne ikke hente klienter.");
    } finally {
      if (inventoryRequest.current === request) {
        inventoryRequest.current = null;
        if (inventoryActive.current) setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    // One scoped organization read per page mount, never per keystroke/poll.
    // Access restrictions are enforced by the existing organizations endpoint.
    let active = true;
    setOrganizationError("");
    getOrganizations().then((items) => {
      if (!active) return;
      if (!Array.isArray(items)) throw new Error("Ugyldig organisationsliste");
      setOrganizations(items);
    }).catch(() => {
      if (active) setOrganizationError("Organisationsnavne kunne ikke indlæses. Søgning på organisation kan være ufuldstændig.");
    });
    return () => { active = false; };
  }, [organizationReload]);

  useEffect(() => {
    inventoryActive.current = true;
    void load();
    const refreshVisible = () => {
      if (document.visibilityState !== "hidden") void load();
    };
    const timer = window.setInterval(refreshVisible, 60_000);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      inventoryActive.current = false;
      inventoryRequest.current?.abort();
      inventoryRequest.current = null;
      document.removeEventListener("visibilitychange", refreshVisible);
      window.clearInterval(timer);
    };
  }, [load]);

  useEffect(() => {
    const applyVisibility = () => {
      if (document.visibilityState !== "hidden") {
        if (hiddenTimerRef.current) {
          window.clearTimeout(hiddenTimerRef.current);
          hiddenTimerRef.current = null;
        }
        setPageMediaActive(true);
        return;
      }
      if (!hiddenTimerRef.current) {
        hiddenTimerRef.current = window.setTimeout(() => {
          hiddenTimerRef.current = null;
          if (document.visibilityState === "hidden") setPageMediaActive(false);
        }, PAGE_HIDDEN_WARM_GRACE_MS);
      }
    };
    document.addEventListener("visibilitychange", applyVisibility);
    return () => {
      document.removeEventListener("visibilitychange", applyVisibility);
      if (hiddenTimerRef.current) window.clearTimeout(hiddenTimerRef.current);
    };
  }, []);

  const organizationNameMap = useMemo(() => organizationNamesById(organizations), [organizations]);
  const sortedClients = useMemo(
    () => sortLivestreamClients(
      clients.filter((client) => clientMatchesSearch(client, search, organizationNameMap) &&
        (presenceFilter === "all" || clientPresenceState(client) === presenceFilter)),
      sortOrder,
      organizationNameMap,
    ),
    [clients, search, sortOrder, organizationNameMap, presenceFilter],
  );
  const safePage = Math.min(page, Math.max(0, Math.ceil(sortedClients.length / PAGE_SIZE) - 1));
  const visibleClients = sortedClients.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);
  const onlineCount = clients.filter((client) => clientPresenceState(client) === "online").length;
  const offlineCount = clients.filter((client) => clientPresenceState(client) === "offline").length;
  const unknownCount = clients.length - onlineCount - offlineCount;

  return (
    <Stack spacing={2}>
      <Paper
        elevation={0}
        sx={{
          p: 2,
          borderRadius: 2,
          background: "rgba(15,23,42,0.72)",
          border: "1px solid rgba(148,163,184,0.30)",
        }}
      >
        <Stack direction={{ xs: "column", md: "row" }} spacing={1.5} sx={{ justifyContent: "space-between", alignItems: { md: "center" } }}>
          <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
            <GridViewIcon />
            <Box>
              <Typography variant="h6" sx={{ fontWeight: 950 }}>Livestream oversigt</Typography>
              <Typography variant="body2" color="text.secondary">
                Viser godkendte klienter og deres aktuelle livestream. Previews aktiveres efter behov.
              </Typography>
            </Box>
          </Stack>
          <AdminRefreshButton onClick={() => void load()} loading={loading} ariaLabel="Opdater livestreams" />
        </Stack>
      </Paper>

      <Paper elevation={0} sx={{ p: 1.5, borderRadius: 2, background: "rgba(15,23,42,0.72)", border: "1px solid rgba(148,163,184,0.30)" }}>
        <Stack direction={{ xs: "column", md: "row" }} spacing={1.5}>
          <TextField
            type="search"
            size="small"
            fullWidth
            label="Søg i livestream"
            placeholder="Organisation, klient, lokation eller klient-ID"
            value={search}
            onChange={(event) => { setSearch(event.target.value); setPage(0); }}
            slotProps={{ htmlInput: { maxLength: 160 } }}
          />
          <TextField
            select
            size="small"
            label="Sortér efter"
            value={sortOrder}
            onChange={(event) => { setSortOrder(event.target.value); setPage(0); }}
            sx={{ minWidth: { xs: "100%", md: 250 } }}
          >
            <MenuItem value="online">Online først</MenuItem>
            <MenuItem value="name">Klientnavn A–Å</MenuItem>
            <MenuItem value="name_desc">Klientnavn Å–A</MenuItem>
            <MenuItem value="organization">Organisation A–Å</MenuItem>
            <MenuItem value="location">Lokation A–Å</MenuItem>
            <MenuItem value="manual">Rækkefølge fra Clientlist</MenuItem>
          </TextField>
          <TextField select size="small" label="Klientstatus" value={presenceFilter}
            onChange={(event) => { setPresenceFilter(event.target.value); setPage(0); }}
            disabled={!inventoryValid} sx={{ minWidth: { xs: "100%", md: 160 } }}>
            <MenuItem value="all">Alle</MenuItem>
            <MenuItem value="online">Online</MenuItem>
            <MenuItem value="offline">Offline</MenuItem>
            <MenuItem value="unknown">Ukendt status</MenuItem>
          </TextField>
        </Stack>
        <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap" sx={{ mt: 1 }}>
          <Typography variant="caption" color="text.secondary">
            {inventoryValid ? `${sortedClients.length} af ${clients.length} godkendte klienter` : "Klientliste ikke verificeret"}
          </Typography>
          {inventoryValid && <>
            <Chip size="small" label={`${onlineCount} online`} sx={compactDarkChipSx("success", { height: 28 })} />
            <Chip size="small" label={`${offlineCount} offline`} sx={compactDarkChipSx("neutral", { height: 28 })} />
            {unknownCount > 0 && <Chip size="small" label={`${unknownCount} ukendt`} sx={compactDarkChipSx("neutral", { height: 28 })} />}
          </>}
          <Box sx={{ flex: 1 }} />
          <Typography variant="caption" color="text.secondary">{sortedClients.length ? safePage * PAGE_SIZE + 1 : 0}–{Math.min(sortedClients.length, (safePage + 1) * PAGE_SIZE)}</Typography>
          <Button size="small" disabled={safePage === 0} onClick={() => setPage(safePage - 1)}>Forrige</Button>
          <Button size="small" disabled={(safePage + 1) * PAGE_SIZE >= sortedClients.length} onClick={() => setPage(safePage + 1)}>Næste</Button>
        </Stack>
      </Paper>

      {error && <Alert severity="error">{error}</Alert>}
      {organizationError && <Alert severity="warning" action={<Button size="small" color="inherit" onClick={() => setOrganizationReload((n) => n + 1)}>Prøv igen</Button>}>{organizationError}</Alert>}
      {loading && sortedClients.length === 0 ? (
        <Stack sx={{ minHeight: 240, alignItems: "center", justifyContent: "center" }}><CircularProgress /></Stack>
      ) : sortedClients.length === 0 ? (
        <Alert severity={inventoryValid ? "info" : "warning"}>{inventoryValid ? "Ingen godkendte klienter matcher søgningen." : "Klientoversigten er ikke verificeret."}</Alert>
      ) : (
        <Box
          sx={{
            display: "grid",
            gridTemplateColumns: { xs: "1fr", sm: "repeat(2, minmax(0, 1fr))", xl: "repeat(3, minmax(0, 1fr))" },
            // Do not change desktop. Landscape phones often cross sm.
            "@media (hover: none) and (pointer: coarse) and (max-width: 1023.95px)": {
              gridTemplateColumns: "minmax(0, 1fr)",
            },
            gap: 1.5,
          }}
        >
          {visibleClients.map((client) => (
            <LivestreamTile key={client.id} client={client} pageMediaActive={pageMediaActive && inventoryValid} inventoryValid={inventoryValid} />
          ))}
        </Box>
      )}
    </Stack>
  );
}
