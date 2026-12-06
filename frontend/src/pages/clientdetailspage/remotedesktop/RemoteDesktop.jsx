import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import {
  Box,
  Button,
  Chip,
  CircularProgress,
  Container,
  Divider,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Paper,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import RefreshIcon from "@mui/icons-material/Refresh";
import MonitorIcon from "@mui/icons-material/Monitor";
import FolderOutlinedIcon from "@mui/icons-material/FolderOutlined";
import CampaignOutlinedIcon from "@mui/icons-material/CampaignOutlined";
import KeyboardIcon from "@mui/icons-material/Keyboard";
import MouseIcon from "@mui/icons-material/Mouse";
import FullscreenIcon from "@mui/icons-material/Fullscreen";
import {
  apiUrl,
  authHeaders,
  createBrowserWsTicket,
  getBrowserWsProtocols,
  getClient,
  getNativeRdpEligibility,
  getChromeStatus,
  createScopedControlRoomRealtimeCapability,
  waitForControlRoomRealtime,
  getAuthSessionSignal,
  assertActiveAuthSession,
  getOrganizations,
  getRemoteDesktopBrowserWsUrl,
  openRemoteDesktopBrowserHttpRelay,
  sendRemoteDesktopBrowserHttpRelay,
  pollRemoteDesktopBrowserHttpRelay,
  closeRemoteDesktopBrowserHttpRelay,
} from "../../../api";
import RemoteDesktopFileManager from "./RemoteDesktopFileManager";
import NativeRdpViewer from "./NativeRdpViewer";
import { installNativeRdpPageLifecycle } from "./nativeRdpPageLifecycle.mjs";
import { createLatestRemoteFramePainter } from "./latestRemoteFramePainter.mjs";
import { createRemoteDesktopTiming } from "./remoteDesktopTiming.mjs";
import { frameObservation, frameObservationText } from "./remoteDesktopFrameFreshness.mjs";
import { createLatestPointerMoveScheduler } from "./latestPointerMoveScheduler.mjs";
import { createHttpRelaySocket, createWebSocketWithHttpsFallback } from "../../../api/httpRelaySocket";
import AppSnackbar from "../../../components/AppSnackbar";
import {
  buildRemoteDesktopBrowserDownloadUrl,
  buildRemoteDesktopUploadMultipleUrl,
} from "./remoteDesktopUrls";
import {
  getEffectiveDisplayResolution,
  getRemoteDesktopCaptureResolution,
  formatDisplayResolution,
} from "../../../utils/displayResolution";
import { compactDarkChipSx } from "../../../utils/chipStyles";
import { createRealtimeRequestScope, realtimeRetryDelayMs, waitForRealtimeRetry } from "../../../utils/controlRoomRealtimeLifecycle.mjs";
import {
  getRemoteKeyboardAction,
  REMOTE_KEYBOARD_MODE_MAC,
  REMOTE_KEYBOARD_MODE_STANDARD,
} from "./remoteKeyboardMapping";

function clamp(n, min, max) {
  return Math.max(min, Math.min(max, n));
}

function getRemoteScreenGeometryFromMessage(msg, allowWidthHeightFallback = false) {
  const width =
    Number(msg?.screen_width || msg?.screenWidth || msg?.source_width || msg?.sourceWidth || msg?.remote_width || msg?.remoteWidth || 0) ||
    (allowWidthHeightFallback ? Number(msg?.width || 0) : 0);
  const height =
    Number(msg?.screen_height || msg?.screenHeight || msg?.source_height || msg?.sourceHeight || msg?.remote_height || msg?.remoteHeight || 0) ||
    (allowWidthHeightFallback ? Number(msg?.height || 0) : 0);

  if (width > 0 && height > 0) {
    return { width: Math.round(width), height: Math.round(height) };
  }
  return null;
}


function formatBytes(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "";
  const bytes = Number(value);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const UPLOAD_TOTAL_LIMIT_BYTES = 100 * 1024 * 1024;
// Bounded active rate plus smaller JPEGs reduce WSS head-of-line pressure.
// Native screen geometry and input coordinates remain unchanged.
const RD_ACTIVE_FPS = 8;
const RD_WS_JPEG_QUALITY = 72;
const RD_HTTPS_JPEG_QUALITY = 65;
const RD_IDLE_FPS = 1;
const RD_DEEP_IDLE_FPS = 0.2;
const RD_IDLE_AFTER_MS = 20_000;
const RD_DEEP_IDLE_AFTER_MS = 120_000;
const RD_HIDDEN_WARM_GRACE_MS = 30_000;

function sumFileSizes(files) {
  return Array.from(files || []).reduce((sum, file) => sum + Number(file?.size || 0), 0);
}

function clampProgressPercent(value) {
  if (!Number.isFinite(Number(value))) return null;
  return Math.max(0, Math.min(100, Math.round(Number(value))));
}

function xhrUploadFormData(url, formData, { headers = {}, onProgress } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    xhr.withCredentials = true;
    Object.entries(headers || {}).forEach(([key, value]) => {
      if (value !== undefined && value !== null) xhr.setRequestHeader(key, String(value));
    });
    xhr.upload.onprogress = (event) => {
      if (typeof onProgress !== "function") return;
      const percent = event.lengthComputable && event.total > 0
        ? clampProgressPercent((event.loaded / event.total) * 100)
        : null;
      onProgress({ loaded: event.loaded, total: event.lengthComputable ? event.total : null, percent });
    };
    xhr.onerror = () => reject(new Error("Upload-forbindelsen fejlede."));
    xhr.onabort = () => reject(new Error("Upload blev afbrudt."));
    xhr.onload = () => {
      let data = {};
      try { data = xhr.responseText ? JSON.parse(xhr.responseText) : {}; } catch { data = {}; }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new Error(data?.detail || data?.message || `Upload fejlede (${xhr.status})`));
        return;
      }
      resolve(data);
    };
    xhr.send(formData);
  });
}

function xhrDownloadBlob(url, { headers = {}, onProgress } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("GET", url, true);
    xhr.withCredentials = true;
    xhr.responseType = "blob";
    Object.entries(headers || {}).forEach(([key, value]) => {
      if (value !== undefined && value !== null) xhr.setRequestHeader(key, String(value));
    });
    xhr.onprogress = (event) => {
      if (typeof onProgress !== "function") return;
      const percent = event.lengthComputable && event.total > 0
        ? clampProgressPercent((event.loaded / event.total) * 100)
        : null;
      onProgress({ loaded: event.loaded, total: event.lengthComputable ? event.total : null, percent });
    };
    xhr.onerror = () => reject(new Error("Download-forbindelsen fejlede."));
    xhr.onabort = () => reject(new Error("Download blev afbrudt."));
    xhr.onload = async () => {
      if (xhr.status < 200 || xhr.status >= 300) {
        let detail = `Download fejlede (${xhr.status})`;
        try {
          const text = await xhr.response?.text?.();
          const data = text ? JSON.parse(text) : {};
          detail = data?.detail || data?.message || detail;
        } catch {}
        reject(new Error(detail));
        return;
      }
      resolve(xhr.response);
    };
    xhr.send();
  });
}

export default function RemoteDesktop() {
  const { clientId } = useParams();

  const [client, setClient] = useState(null);
  const [confirmedDisplay, setConfirmedDisplay] = useState(null);
  const [organizations, setOrganizations] = useState([]);

  const wsRef = useRef(null);
  const connectAttemptRef = useRef(0);
  const connectRef = useRef(null);
  const reconnectTimerRef = useRef(null);
  const reconnectAttemptRef = useRef(0);
  const imgRef = useRef(null);
  const containerRef = useRef(null);
  const fileInputRef = useRef(null);
  const dragCounterRef = useRef(0);
  const mouseDownRef = useRef(false);
  const pingSentAtRef = useRef(null);
  const shoutAckTimerRef = useRef(null);
  const shoutCorrelationRef = useRef(false);
  const shoutRequestIdRef = useRef(null);
  const shoutCompletionIdRef = useRef(null);
  const fileBrowserPathRef = useRef("");
  const fileBrowserShowHiddenRef = useRef(false);
  const pendingDeleteCountRef = useRef(0);
  const pendingDeleteTotalRef = useRef(0);
  const pendingDeleteErrorsRef = useRef([]);
  const streamModeRef = useRef("stopped");
  const lastInteractionAtRef = useRef(Date.now());
  const pageVisibleRef = useRef(document.visibilityState !== "hidden");
  const hiddenStopTimerRef = useRef(null);

  const [connected, setConnected] = useState(false);
  const [agentConnected, setAgentConnected] = useState(false);
  const [sessionId, setSessionId] = useState(null);
  const [nativeAdmission, setNativeAdmission] = useState(null);
  const nativeAdmissionReady = nativeAdmission?.clientId === Number(clientId) && !nativeAdmission.failed;
  const nativeRequested = nativeAdmissionReady && nativeAdmission.available === true;
  const nativeRdpMode = nativeRequested;
  // 63D-49: opaque, one-use ECDH ciphertext only. No RDP credentials here.
  const [nativeRdpAutologinMessage, setNativeRdpAutologinMessage] = useState(null);
  const [nativeTransport, setNativeTransport] = useState(null);
  const nativeRdpModeRef = useRef(nativeRequested);
  const [status, setStatus] = useState("Ikke forbundet");
  const [error, setError] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [hasRemoteFrame, setHasRemoteFrame] = useState(false);
  const firstFrameRef = useRef(false);
  // Bounded, browser-only timings; no network, secrets or JPEGs in React state.
  const frameTimingRef = useRef(null);
  if (frameTimingRef.current === null) {
    frameTimingRef.current = createRemoteDesktopTiming({ now: () => performance.now() });
  }
  const lastTimingUiAtRef = useRef(0);
  const [browserFrameTiming, setBrowserFrameTiming] = useState(null);
  const framePainter = useMemo(() => createLatestRemoteFramePainter({
    requestFrame: (callback) => window.requestAnimationFrame(callback),
    cancelFrame: (id) => window.cancelAnimationFrame(id),
    getImage: () => imgRef.current,
    now: () => performance.now(),
    onFrameReceived: () => frameTimingRef.current.frameReceived(),
    onFrameAssigned: (metadata) => frameTimingRef.current.frameAssigned(metadata),
  }), []);
  const lastFrameStateChangeRef = useRef(0);
  const lastFrameGeometryRef = useRef(null);
  const [transportMode, setTransportMode] = useState(null);
  const [roundTripMs, setRoundTripMs] = useState(null);
  const [screenSize, setScreenSize] = useState({ width: null, height: null });
  const [lastFrameObservation, setLastFrameObservation] = useState(null);
  const [frameAgeTick, setFrameAgeTick] = useState(0);
  const [keyboardEnabled, setKeyboardEnabled] = useState(false);
  const [keyboardMode, setKeyboardMode] = useState(REMOTE_KEYBOARD_MODE_STANDARD);
  const [activeTab, setActiveTab] = useState("desktop");
  const [nativeDesktopWanted, setNativeDesktopWanted] = useState(true);
  const [idleWarning, setIdleWarning] = useState(null);
  const [idleSeconds, setIdleSeconds] = useState(60);
  const [idleStopped, setIdleStopped] = useState(false);
  const idleStoppedRef = useRef(false);
  const markIdleStopped = useCallback(() => {
    idleStoppedRef.current = true;
    setIdleStopped(true);
    setIdleWarning(null);
    setNativeDesktopWanted(false);
  }, []);
  useEffect(() => {
    idleStoppedRef.current = false;
    setIdleStopped(false);
    setIdleWarning(null);
    setNativeDesktopWanted(true);
  }, [clientId]);
  useEffect(() => {
    if (!nativeDesktopWanted) {
      setIdleWarning(null);
      setNativeTransport(null);
    }
  }, [nativeDesktopWanted]);
  useEffect(() => {
    if (!idleWarning) return undefined;
    const tick = () => setIdleSeconds(Math.max(0, Math.ceil((idleWarning.deadline - Date.now()) / 1000)));
    tick();
    const timer = window.setInterval(tick, 250);
    return () => window.clearInterval(timer);
  }, [idleWarning]);
  const [dragOverUpload, setDragOverUpload] = useState(false);
  const [shoutText, setShoutText] = useState("");
  const [shoutSending, setShoutSending] = useState(false);
  const [shoutOpen, setShoutOpen] = useState(false);
  useEffect(() => {
    setShoutOpen(false);
    setShoutText("");
    setShoutSending(false);
  }, [clientId]);
  const [transferFiles, setTransferFiles] = useState([]);
  const [transferUploading, setTransferUploading] = useState(false);
  const [transferStatus, setTransferStatus] = useState("");
  const [transferProgress, setTransferProgress] = useState(null);
  const [transferError, setTransferError] = useState("");
  const [fileBrowserPath, setFileBrowserPath] = useState("");
  const [fileBrowserDisplayPath, setFileBrowserDisplayPath] = useState("");
  const [fileBrowserParentPath, setFileBrowserParentPath] = useState("");
  const [fileBrowserShortcuts, setFileBrowserShortcuts] = useState([]);
  const [fileBrowserEntries, setFileBrowserEntries] = useState([]);
  const [fileBrowserLoading, setFileBrowserLoading] = useState(false);
  const [fileBrowserShowHidden, setFileBrowserShowHidden] = useState(false);
  const [fileBrowserError, setFileBrowserError] = useState("");
  const [fileDownloadStatus, setFileDownloadStatus] = useState("");
  const [fileDownloadProgress, setFileDownloadProgress] = useState(null);
  const [fileDownloadingPath, setFileDownloadingPath] = useState("");
  const [fileOperationBusy, setFileOperationBusy] = useState(false);
  const [fileOperationStatus, setFileOperationStatus] = useState("");
  const [selectedFilePaths, setSelectedFilePaths] = useState([]);

  const canControl = connected && agentConnected && sessionId;

  const effectiveRemoteResolution = useMemo(
    () => getEffectiveDisplayResolution(client, screenSize),
    [client, screenSize]
  );
  const effectiveRemoteAspectRatio = `${effectiveRemoteResolution.width} / ${effectiveRemoteResolution.height}`;
  const effectiveRemoteResolutionText = formatDisplayResolution(effectiveRemoteResolution);
  const remoteCaptureResolution = useMemo(
    () => getRemoteDesktopCaptureResolution(client, screenSize),
    [client, screenSize]
  );
  const remoteCaptureResolutionText = formatDisplayResolution(remoteCaptureResolution);
  const streamStartPayload = useMemo(() => ({
    type: "start_stream",
    // Native geometry is authoritative on the physical client. The browser
    // must not turn stale inventory/fallback dimensions into a capture cap.
    native: true,
    quality: RD_WS_JPEG_QUALITY,
  }), []);
  const streamStartPayloadRef = useRef(streamStartPayload);
  const effectiveRemoteResolutionTextRef = useRef(effectiveRemoteResolutionText);
  const remoteCaptureResolutionTextRef = useRef(remoteCaptureResolutionText);

  useEffect(() => {
    streamStartPayloadRef.current = streamStartPayload;
  }, [streamStartPayload]);

  useEffect(() => {
    effectiveRemoteResolutionTextRef.current = effectiveRemoteResolutionText;
    remoteCaptureResolutionTextRef.current = remoteCaptureResolutionText;
  }, [effectiveRemoteResolutionText, remoteCaptureResolutionText]);

  useEffect(() => {
    let cancelled = false;

    async function loadClient() {
      if (!clientId) return;
      try {
        const [clientData, organizationData] = await Promise.all([
          getClient(clientId),
          getOrganizations().catch(() => []),
        ]);
        if (!cancelled) {
          setClient(clientData || null);
          setOrganizations(Array.isArray(organizationData) ? organizationData : []);
        }
      } catch {
        if (!cancelled) {
          setClient(null);
          setOrganizations([]);
        }
      }
    }

    loadClient();
    return () => {
      cancelled = true;
    };
  }, [clientId]);

  // One explicit authenticated capability read per client page. A failed
  // read does not open another transport; no polling or build-time ID list.
  useEffect(() => {
    if (!clientId) return undefined;
    const controller = new AbortController();
    const id = Number(clientId);
    getNativeRdpEligibility(clientId, { signal: controller.signal }).then(value => {
      if (controller.signal.aborted) return;
      if (value?.client_id !== id || typeof value.native_transport_admitted !== "boolean") {
        throw new Error("Ugyldigt Remote Desktop-adgangssvar");
      }
      setNativeAdmission({ clientId: id, available: value.native_transport_admitted, failed: false });
    }).catch(() => {
      if (!controller.signal.aborted) {
        setNativeAdmission({ clientId: id, available: false, failed: true });
        setError("Remote Desktop-adgang kunne ikke kontrolleres. Genindlæs siden.");
      }
    });
    return () => controller.abort();
  }, [clientId]);

  // Existing scoped UI wake channel; no interval-based geometry polling.
  useEffect(() => {
    setConfirmedDisplay(null);
    if (!nativeRequested || !clientId) return undefined;
    let scope = null;
    const syncVisibility = () => {
      scope?.cancel();
      scope = null;
      if (document.visibilityState === "hidden") return;
      const current = createRealtimeRequestScope(getAuthSessionSignal());
      scope = current;
      const { signal } = current;
      const run = async () => {
        let capability = null;
        let generation = 0;
        let failures = 0;
        let refresh = true;
        while (!signal.aborted) {
          try {
            assertActiveAuthSession(signal);
            if (!capability) {
              const issued = await createScopedControlRoomRealtimeCapability(clientId, signal);
              signal.throwIfAborted();
              capability = issued?.capability;
              generation = Number(issued?.generation || 0);
              if (!capability) throw new Error("Realtime capability missing");
              refresh = true;
            }
            if (refresh) {
              const snapshot = await getChromeStatus(clientId, { signal });
              signal.throwIfAborted();
              const width = snapshot?.display_resolution_current_width;
              const height = snapshot?.display_resolution_current_height;
              if ([width, height].every(value => Number.isSafeInteger(value) && value > 0 && value <= 32768)) {
                setConfirmedDisplay(previous => previous?.clientId === Number(clientId) && previous.width === width && previous.height === height
                  ? previous : { clientId: Number(clientId), width, height });
              } else {
                setConfirmedDisplay(null);
              }
              refresh = false;
            }
            const wake = await waitForControlRoomRealtime(capability, generation, 25, signal);
            signal.throwIfAborted();
            const next = Number(wake?.generation || generation);
            refresh = wake?.changed === true || next > generation;
            generation = Math.max(generation, next);
            failures = 0;
          } catch (error) {
            capability = null;
            if (signal.aborted || error?.name === "AbortError" || error?.status === 403) break;
            await waitForRealtimeRetry(realtimeRetryDelayMs(++failures, error), signal);
          }
        }
      };
      void run();
    };
    syncVisibility();
    document.addEventListener("visibilitychange", syncVisibility);
    return () => {
      document.removeEventListener("visibilitychange", syncVisibility);
      scope?.cancel();
    };
  }, [clientId, nativeRequested]);

  const send = useCallback((payload) => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    try {
      ws.send(JSON.stringify(payload));
      return true;
    } catch {
      // HTTPS fallback explicitly fails closed on input backpressure.
      // Do not report a click, key or release as successfully queued.
      return false;
    }
  }, []);

  // A throttled move must still reach its final position when movement stops.
  // Flush it before down/up, click and wheel to preserve input ordering.
  const pointerMoves = useMemo(() => createLatestPointerMoveScheduler({
    now: () => performance.now(),
    schedule: (callback, delay) => window.setTimeout(callback, delay),
    cancel: (id) => window.clearTimeout(id),
    send,
  }), [send]);
  useEffect(() => () => pointerMoves.clear(), [pointerMoves]);

  // Measures browser-to-backend round trip through the actual transport.
  // No database query or client credential is involved. It is not presented
  // as end-to-end mouse-to-screen latency.
  useEffect(() => {
    if (!connected) return undefined;
    const measure = () => {
      const now = performance.now();
      if (pingSentAtRef.current != null && now - pingSentAtRef.current < 15_000) return;
      pingSentAtRef.current = now;
      if (!send({ type: "ping" })) pingSentAtRef.current = null;
    };
    measure();
    const timer = window.setInterval(measure, 10_000);
    return () => {
      window.clearInterval(timer);
      pingSentAtRef.current = null;
    };
  }, [connected, send]);

  const showActionMessage = useCallback((message) => {
    setActionMessage(String(message || ""));
  }, []);

  // Newest-only, bounded presentation; the actual JPEG never enters React state.
  const paintLatestFrame = useCallback(() => framePainter.flush(), [framePainter]);
  useEffect(() => {
    if (hasRemoteFrame) paintLatestFrame();
  }, [hasRemoteFrame, paintLatestFrame]);
  useEffect(() => () => framePainter.clear(), [framePainter]);

  const startStream = useCallback((mode = "active", force = false) => {
    if (nativeRdpModeRef.current) return false;
    const fps = mode === "deep_idle" ? RD_DEEP_IDLE_FPS : mode === "idle" ? RD_IDLE_FPS : RD_ACTIVE_FPS;
    if (!force && streamModeRef.current === mode) return true;
    const quality = wsRef.current?.transport === "https_long_poll"
      ? RD_HTTPS_JPEG_QUALITY : streamStartPayloadRef.current.quality;
    const ok = send({ ...streamStartPayloadRef.current, fps, quality });
    if (ok) streamModeRef.current = mode;
    return ok;
  }, [send]);

  const stopStream = useCallback(() => {
    const ok = send({ type: "stop_stream" });
    streamModeRef.current = "stopped";
    return ok;
  }, [send]);

  const markRemoteActivity = useCallback(() => {
    lastInteractionAtRef.current = Date.now();
    if (pageVisibleRef.current) startStream("active");
  }, [startStream]);

  const connect = useCallback(async () => {
    if (!clientId || !nativeAdmissionReady || (nativeRequested && (!window.crossOriginIsolated || idleStoppedRef.current))) return;
    const attemptId = ++connectAttemptRef.current;
    if (reconnectTimerRef.current) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }

    const scheduleReconnect = (reason = "") => {
      if (attemptId !== connectAttemptRef.current || reconnectTimerRef.current || idleStoppedRef.current) return;
      const baseDelay = Math.min(1000 * (2 ** Math.min(reconnectAttemptRef.current, 4)), 10_000);
      const delay = Math.round(baseDelay * (0.8 + Math.random() * 0.4));
      reconnectAttemptRef.current += 1;
      setStatus(`${reason || "Forbindelse afbrudt"} · genopretter …`);
      reconnectTimerRef.current = window.setTimeout(() => {
        reconnectTimerRef.current = null;
        void connectRef.current?.();
      }, delay);
    };

    try {
      if (wsRef.current) {
        wsRef.current.close();
      }
    } catch {}

    setError("");
    setStatus("Forbinder...");
    setConnected(false);
    setAgentConnected(false);
    setSessionId(null);
    setNativeRdpAutologinMessage(null);
    setNativeTransport(null);
    setKeyboardEnabled(false);
    nativeRdpModeRef.current = nativeRequested;
    setHasRemoteFrame(false);
    lastFrameStateChangeRef.current = 0;
    lastFrameGeometryRef.current = null;
    firstFrameRef.current = false;
    framePainter.clear();
    frameTimingRef.current.reset();
    lastTimingUiAtRef.current = 0;
    setBrowserFrameTiming(null);
    setTransportMode(null);
    setRoundTripMs(null);
    pingSentAtRef.current = null;
    setLastFrameObservation(null);
    setScreenSize({ width: null, height: null });
    setFileBrowserEntries([]);
    setFileBrowserPath("");
    setFileBrowserDisplayPath("");
    setFileBrowserParentPath("");
    setFileBrowserShortcuts([]);
    setFileBrowserError("");
    setFileDownloadStatus("");
    setFileDownloadProgress(null);
    setFileDownloadingPath("");
    setFileOperationBusy(false);
    setFileOperationStatus("");
    setSelectedFilePaths([]);
    dragCounterRef.current = 0;
    fileBrowserPathRef.current = "";
    fileBrowserShowHiddenRef.current = false;
    setFileBrowserShowHidden(false);
    mouseDownRef.current = false;

    let ticket;
    try {
      ticket = await createBrowserWsTicket(clientId, "remote_desktop");
    } catch (err) {
      if (attemptId === connectAttemptRef.current) {
        setError(err?.message || "Kunne ikke oprette en sikker WebSocket-forbindelse.");
        scheduleReconnect("WebSocket-godkendelse fejlede");
      }
      return;
    }

    if (attemptId !== connectAttemptRef.current) return;

    let ws;
    try {
      if (nativeRequested && import.meta.env.VITE_NATIVE_RDP_TRANSPORT === "https") {
        if (import.meta.env.VITE_NATIVE_BINARY_HTTPS_ENABLED !== "true") throw new Error("ClientFlow HTTPS er ikke godkendt");
        const opened = await openRemoteDesktopBrowserHttpRelay(clientId);
        const relayId = String(opened?.relay_id || "");
        if (!relayId) throw new Error("ClientFlow-forbindelsen kunne ikke oprettes");
        if (attemptId !== connectAttemptRef.current || idleStoppedRef.current) {
          void closeRemoteDesktopBrowserHttpRelay(clientId, relayId).catch(() => {});
          return;
        }
        ws = createHttpRelaySocket({
          relayId,
          sendPayload: payload => sendRemoteDesktopBrowserHttpRelay(clientId, relayId, payload),
          pollMessages: () => pollRemoteDesktopBrowserHttpRelay(clientId, relayId, 25),
          closeRelay: () => closeRemoteDesktopBrowserHttpRelay(clientId, relayId),
        });
        ws.transport = "https_long_poll";
      } else ws = nativeRequested ? new WebSocket(
        getRemoteDesktopBrowserWsUrl(clientId), getBrowserWsProtocols(ticket)
      ) : createWebSocketWithHttpsFallback({
        openWebSocket: () => new WebSocket(
          getRemoteDesktopBrowserWsUrl(clientId),
          getBrowserWsProtocols(ticket)
        ),
        openHttpsRelay: async () => {
          const opened = await openRemoteDesktopBrowserHttpRelay(clientId);
          const relayId = String(opened?.relay_id || "");
          if (!relayId) throw new Error("Remote Desktop HTTPS-fallback mangler relay-id");
          return createHttpRelaySocket({
            relayId,
            sendPayload: (payload) => sendRemoteDesktopBrowserHttpRelay(clientId, relayId, payload),
            pollMessages: () => pollRemoteDesktopBrowserHttpRelay(clientId, relayId, 25),
            closeRelay: () => closeRemoteDesktopBrowserHttpRelay(clientId, relayId),
          });
        },
      });
    } catch (err) {
      setError(err?.message || "Kunne ikke åbne WebSocket-forbindelsen.");
      setStatus("WebSocket-fejl");
      if (nativeRequested && import.meta.env.VITE_NATIVE_RDP_TRANSPORT !== "https") scheduleReconnect("Forbindelsen kunne ikke oprettes");
      return;
    }
    wsRef.current = ws;

    ws.onopen = () => {
      if (attemptId !== connectAttemptRef.current) return;
      reconnectAttemptRef.current = 0;
      setError("");
      setConnected(true);
      setTransportMode(ws.transport);
      setStatus(ws.transport === "https_long_poll" ? "Browser forbundet via HTTPS-fallback" : "Browser forbundet");
    };

    ws.onclose = (event) => {
      if (attemptId !== connectAttemptRef.current) return;
      setConnected(false);
      setSessionId(null);
      setNativeRdpAutologinMessage(null);
      setNativeTransport(null);
      pointerMoves.clear();
      setTransportMode(null);
      setAgentConnected(false);
      setKeyboardEnabled(false);
      setIdleWarning(null);
      if (shoutAckTimerRef.current) {
        window.clearTimeout(shoutAckTimerRef.current);
        shoutAckTimerRef.current = null;
        setShoutSending(false);
        setError("Forbindelsen blev afbrudt, før Shout out blev bekræftet.");
      }
      if (nativeRequested && event.code === 4408) {
        markIdleStopped();
        setStatus("ClientFlow-forbindelsen blev afsluttet på grund af inaktivitet.");
        return;
      }
      if (nativeRequested && [4401, 4403, 1008].includes(event.code)) {
        setStatus("Forbindelsen er ikke længere godkendt.");
        return;
      }
      scheduleReconnect(`Forbindelse lukket${event.reason ? `: ${event.reason}` : ""}`);
    };

    ws.onerror = () => {
      if (attemptId !== connectAttemptRef.current) return;
      setError("WebSocket-fejl");
      setStatus("WebSocket-fejl");
    };

    ws.onmessage = (event) => {
      if (attemptId !== connectAttemptRef.current) return;
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }

      if (msg.type === "native_rdp_transport") {
        if (!nativeRequested || typeof msg.session_id !== "string" ||
            typeof msg.tunnel_id !== "string") return;
        if (msg.phase === "closed") {
          setNativeTransport(previous => previous?.session_id === msg.session_id &&
            previous?.tunnel_id === msg.tunnel_id ? null : previous);
        } else if (msg.phase === "ready" && ["wss", "https"].includes(msg.browser) &&
                   ["wss", "https"].includes(msg.agent)) {
          setNativeTransport({ session_id: msg.session_id, tunnel_id: msg.tunnel_id,
            browser: msg.browser, agent: msg.agent });
        }
        return;
      }

      if (msg.type === "native_rdp_idle") {
        if (msg.phase === "warning" && Number.isInteger(msg.seconds) && msg.seconds >= 1 && msg.seconds <= 60 &&
            typeof msg.request_id === "string") {
          setIdleSeconds(msg.seconds);
          setIdleWarning({ requestId: msg.request_id, deadline: Date.now() + msg.seconds * 1000 });
        } else if (msg.phase === "reset") {
          setIdleWarning(previous => previous?.requestId === msg.request_id ? null : previous);
        } else if (msg.phase === "expired") {
          markIdleStopped();
        }
        return;
      }

      if (msg.type === "native_rdp_autologin_envelope" ||
          msg.type === "native_rdp_autologin_denied") {
        setNativeRdpAutologinMessage(msg);
        return;
      }

      if (msg.type === "pong") {
        if (pingSentAtRef.current !== null) {
          setRoundTripMs(Math.round(Math.max(0, performance.now() - pingSentAtRef.current)));
          pingSentAtRef.current = null;
        }
        return;
      }

      if (msg.type === "hello") {
        shoutCorrelationRef.current = msg.shout_correlation === 1;
        shoutRequestIdRef.current = null;
        shoutCompletionIdRef.current = null;
        setIdleWarning(null);
        setNativeRdpAutologinMessage(null);
        setNativeTransport(null);
        setSessionId(msg.session_id);
        setAgentConnected(!!msg.agent_connected);
        const geometry = getRemoteScreenGeometryFromMessage(msg, true);
        if (geometry) {
          setScreenSize(geometry);
        }
        setStatus(msg.agent_connected ? "Remote desktop klar" : "Venter på klient-agent");
        if (msg.agent_connected) {
          setTimeout(() => {
            if (pageVisibleRef.current) startStream("active", true);
          }, 200);
          setTimeout(() => {
            setFileBrowserLoading(true);
            send({ type: "file_list_request", path: "", show_hidden: fileBrowserShowHiddenRef.current });
          }, 350);
        }
        return;
      }

      if (msg.type === "agent_status") {
        setAgentConnected(!!msg.agent_connected);
        if (!msg.agent_connected) setNativeTransport(null);
        const geometry = getRemoteScreenGeometryFromMessage(msg, true);
        if (geometry) {
          setScreenSize(geometry);
        }
        setStatus(msg.agent_connected ? "Klient-agent forbundet" : "Klient-agent ikke forbundet");
        if (msg.agent_connected) {
          setTimeout(() => {
            if (pageVisibleRef.current) startStream("active", true);
          }, 200);
          setTimeout(() => {
            setFileBrowserLoading(true);
            send({ type: "file_list_request", path: "", show_hidden: fileBrowserShowHiddenRef.current });
          }, 350);
        }
        return;
      }

      if (msg.type === "stream_started") {
        const geometry = getRemoteScreenGeometryFromMessage(msg, false);
        if (geometry) {
          setScreenSize(geometry);
        }
        const captureText = msg.width && msg.height ? `${msg.width}x${msg.height}` : remoteCaptureResolutionTextRef.current;
        const viewingText = geometry ? `${geometry.width}×${geometry.height}` : effectiveRemoteResolutionTextRef.current;
        setStatus(`Stream startet ${captureText}@${msg.fps || "?"}fps · visning ${viewingText}`);
        return;
      }

      if (msg.type === "frame") {
        if (typeof msg.data !== "string" || !msg.data) return;
        framePainter.push(msg.data);
        if (!firstFrameRef.current) {
          firstFrameRef.current = true;
          setHasRemoteFrame(true);
          setStatus("Stream aktiv · modtager skærmbilleder");
        }
        paintLatestFrame();
        const geometry = getRemoteScreenGeometryFromMessage(msg, false);
        if (geometry && (lastFrameGeometryRef.current?.width !== geometry.width ||
                         lastFrameGeometryRef.current?.height !== geometry.height)) {
          lastFrameGeometryRef.current = geometry;
          setScreenSize(geometry);
          setStatus(`Stream aktiv ${geometry.width}x${geometry.height}@${msg.fps || "?"}fps · visning ${geometry.width}×${geometry.height}`);
        }
        // Frame age is UI-only and needs at most one React update per second.
        const now = Date.now();
        if (now - lastFrameStateChangeRef.current >= 1000) {
          lastFrameStateChangeRef.current = now;
          setLastFrameObservation(frameObservation(msg, performance.now()));
        }
        return;
      }

      if (msg.type === "status") {
        setStatus(msg.message || "Status");
        return;
      }

      if (msg.type === "shout_result") {
        // Ignore unsolicited or expired acknowledgements for dialog state.
        if (!shoutAckTimerRef.current) return;
        if (shoutCorrelationRef.current && msg.request_id !== shoutRequestIdRef.current) return;
        shoutCompletionIdRef.current = msg.ok === true && msg.mapped_fullscreen === true
          ? shoutRequestIdRef.current : null;
        shoutRequestIdRef.current = null;
        window.clearTimeout(shoutAckTimerRef.current);
        shoutAckTimerRef.current = null;
        setShoutSending(false);

        if (msg.ok === false) {
          setError(msg.message || "Shout out fejlede på klienten.");
        } else {
          setShoutText("");
          setShoutOpen(false);
          setError("");
          showActionMessage(msg.message || "Shout out vist på klienten");
        }
        return;
      }

      if (msg.type === "shout_completed") {
        if (!shoutCompletionIdRef.current || msg.request_id !== shoutCompletionIdRef.current) return;
        shoutCompletionIdRef.current = null;
        showActionMessage("Shout out afsluttet efter bekræftet fuldskærmsperiode");
        return;
      }

      if (msg.type === "file_activity") {
        markRemoteActivity();
        return;
      }

      if (msg.type === "file_upload_result") {
        if (msg.ok === false) setTransferError(msg.message || "Filoverførsel fejlede på klienten.");
        return;
      }

      if (msg.type === "file_list_result") {
        setFileBrowserLoading(false);
        if (msg.ok === false) {
          setFileBrowserError(msg.message || "Kunne ikke læse filer på klienten.");
          setFileBrowserEntries([]);
        } else {
          setFileBrowserError("");
          fileBrowserPathRef.current = msg.path || "";
          setFileBrowserPath(msg.path || "");
          setFileBrowserDisplayPath(msg.display_path || msg.home_path || "");
          setFileBrowserParentPath(msg.parent_path || "");
          setFileBrowserShortcuts(Array.isArray(msg.shortcuts) ? msg.shortcuts : []);
          setFileBrowserEntries(Array.isArray(msg.entries) ? msg.entries : []);
          setSelectedFilePaths([]);
          if (typeof msg.show_hidden === "boolean") {
            fileBrowserShowHiddenRef.current = msg.show_hidden;
            setFileBrowserShowHidden(msg.show_hidden);
          }
        }
        return;
      }

      if (msg.type === "file_download_result") {
        if (msg.ok === false) {
          setFileDownloadingPath("");
          setFileDownloadStatus("");
          setFileBrowserError(msg.message || "Download fra klient fejlede.");
        } else if (msg.status === "uploading") {
          setFileDownloadStatus(msg.message || "Klient-agenten forbereder filen...");
        }
        return;
      }

      if (msg.type === "file_download_ready") {
        const transferId = msg.transfer_id;
        const filename = msg.filename || "download.bin";
        setFileDownloadStatus(`Downloader ${filename} fra backend...`);

        (async () => {
          try {
            setFileDownloadProgress({ loaded: 0, total: Number(msg.size_bytes || 0) || null, percent: 0 });
            const blob = await xhrDownloadBlob(
              buildRemoteDesktopBrowserDownloadUrl(apiUrl, clientId, transferId),
              {
                headers: authHeaders(),
                onProgress: (progress) => {
                  setFileDownloadProgress(progress);
                  const transferred = formatBytes(progress.loaded);
                  const total = progress.total ? formatBytes(progress.total) : "ukendt størrelse";
                  const percentText = progress.percent !== null ? ` · ${progress.percent}%` : "";
                  setFileDownloadStatus(`Downloader ${filename} · ${transferred} / ${total}${percentText}`);
                },
              }
            );
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            a.remove();
            window.URL.revokeObjectURL(url);
            setFileBrowserError("");
            setFileDownloadProgress({ loaded: blob.size, total: blob.size, percent: 100 });
            setFileDownloadStatus("");
            setFileOperationStatus(`Download klar: ${filename}`);
            window.setTimeout(() => setFileDownloadProgress(null), 1200);
            setSelectedFilePaths([]);
          } catch (err) {
            setFileBrowserError(err?.message || "Download fejlede");
            setFileDownloadProgress(null);
            setFileDownloadStatus("");
          } finally {
            setFileDownloadingPath("");
          }
        })();
        return;
      }

      if (msg.type === "file_delete_result" && pendingDeleteCountRef.current > 0) {
        pendingDeleteCountRef.current = Math.max(0, pendingDeleteCountRef.current - 1);
        if (msg.ok === false) {
          pendingDeleteErrorsRef.current.push(msg.message || "Sletning fejlede.");
        }

        if (pendingDeleteCountRef.current > 0) {
          setFileOperationStatus(`Sletter valgte elementer... ${pendingDeleteCountRef.current} tilbage`);
          return;
        }

        setFileOperationBusy(false);
        setSelectedFilePaths([]);
        if (pendingDeleteErrorsRef.current.length > 0) {
          setFileBrowserError(pendingDeleteErrorsRef.current[0]);
          setFileOperationStatus("");
          pendingDeleteErrorsRef.current = [];
        } else {
          setFileBrowserError("");
          const deletedTotal = Math.max(1, Number(pendingDeleteTotalRef.current || 1));
          setFileOperationStatus(`${deletedTotal} element(er) slettet permanent.`);
        }
        pendingDeleteTotalRef.current = 0;
        send({ type: "file_list_request", path: fileBrowserPathRef.current || "", show_hidden: fileBrowserShowHiddenRef.current });
        return;
      }

      if (["file_delete_result", "file_rename_result", "file_mkdir_result", "file_move_result"].includes(msg.type)) {
        setFileOperationBusy(false);
        if (msg.ok === false) {
          setFileBrowserError(msg.message || "Filhandling fejlede.");
          setFileOperationStatus("");
        } else {
          setFileBrowserError("");
          const successMessage =
            msg.type === "file_delete_result"
              ? "Elementet er slettet permanent."
              : msg.type === "file_rename_result"
              ? "Elementet er omdøbt."
              : msg.type === "file_mkdir_result"
              ? "Mappen er oprettet."
              : msg.type === "file_move_result"
              ? "Elementet er flyttet."
              : "Filhandling gennemført.";
          setFileOperationStatus(successMessage);
          send({ type: "file_list_request", path: fileBrowserPathRef.current || "", show_hidden: fileBrowserShowHiddenRef.current });
        }
        return;
      }

      if (msg.type === "remote_error" || msg.type === "error") {
        setError(msg.message || "Ukendt fejl");
        if (String(msg.message || "").toLowerCase().includes("shout")) {
          if (shoutAckTimerRef.current) {
            window.clearTimeout(shoutAckTimerRef.current);
            shoutAckTimerRef.current = null;
          }
          setShoutSending(false);
        }
        return;
      }
    };
  }, [
    clientId,
    nativeAdmissionReady,
    nativeRequested,
    framePainter,
    markIdleStopped,
    markRemoteActivity,
    paintLatestFrame,
    pointerMoves,
    send,
    startStream,
    showActionMessage,
    setFileOperationStatus,
  ]);

  useEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  useEffect(() => {
    if (!nativeAdmissionReady) return undefined;
    if (nativeRequested && !window.crossOriginIsolated) {
      const url = new URL(window.location.href);
      if (url.searchParams.get("native_rdp") !== "1") {
        url.searchParams.set("native_rdp", "1");
        window.location.replace(url.href);
        return undefined;
      }
      setError("Remote Desktop kunne ikke indlæses sikkert. Genindlæs siden.");
      return undefined;
    }
    connectRef.current = connect;
    void connect();
    const leave = () => {
      // Invalidate pending tickets and callbacks before closing the old socket.
      connectAttemptRef.current += 1;
      if (reconnectTimerRef.current) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (shoutAckTimerRef.current) {
        window.clearTimeout(shoutAckTimerRef.current);
        shoutAckTimerRef.current = null;
      }
      if (hiddenStopTimerRef.current) {
        window.clearTimeout(hiddenStopTimerRef.current);
        hiddenStopTimerRef.current = null;
      }
      const socket = wsRef.current;
      wsRef.current = null;
      try {
        if (!nativeRequested && socket?.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: "stop_stream" }));
        }
      } catch {}
      try {
        socket?.close();
      } catch {}
    };
    const detachPageLifecycle = nativeRequested ? installNativeRdpPageLifecycle(window, {
      leave: () => {
        leave();
        setConnected(false);
        setAgentConnected(false);
        setSessionId(null);
        setNativeRdpAutologinMessage(null);
        setNativeTransport(null);
      },
      restore: () => { void connectRef.current?.(); },
    }) : () => {};
    return () => {
      detachPageLifecycle();
      leave();
    };
  }, [connect, nativeAdmissionReady, nativeRequested]);

  useEffect(() => {
    if (nativeRequested || !connected || !agentConnected) return undefined;

    const applyIdleMode = () => {
      if (!pageVisibleRef.current) return;
      const idleFor = Date.now() - lastInteractionAtRef.current;
      if (idleFor >= RD_DEEP_IDLE_AFTER_MS) startStream("deep_idle");
      else if (idleFor >= RD_IDLE_AFTER_MS) startStream("idle");
      else startStream("active");
    };

    const clearHiddenStopTimer = () => {
      if (hiddenStopTimerRef.current) {
        window.clearTimeout(hiddenStopTimerRef.current);
        hiddenStopTimerRef.current = null;
      }
    };

    const handleVisibility = () => {
      const visible = document.visibilityState !== "hidden";
      pageVisibleRef.current = visible;
      if (!visible) {
        clearHiddenStopTimer();
        // Keep the existing capture warm for a bounded grace. A quick tab
        // switch therefore returns to the same stream/session without a new
        // start handshake. Never start a new capture while already hidden.
        if (streamModeRef.current !== "stopped") {
          hiddenStopTimerRef.current = window.setTimeout(() => {
            hiddenStopTimerRef.current = null;
            if (!pageVisibleRef.current) stopStream();
          }, RD_HIDDEN_WARM_GRACE_MS);
        }
      } else {
        clearHiddenStopTimer();
        lastInteractionAtRef.current = Date.now();
        if (streamModeRef.current === "stopped") {
          startStream("active", true);
        }
      }
    };

    const handleActivity = () => markRemoteActivity();
    document.addEventListener("visibilitychange", handleVisibility);
    window.addEventListener("focus", handleActivity);
    window.addEventListener("pointerdown", handleActivity, { passive: true });
    window.addEventListener("wheel", handleActivity, { passive: true });
    const timer = window.setInterval(applyIdleMode, 5_000);
    applyIdleMode();

    return () => {
      window.clearInterval(timer);
      if (hiddenStopTimerRef.current) {
        window.clearTimeout(hiddenStopTimerRef.current);
        hiddenStopTimerRef.current = null;
      }
      document.removeEventListener("visibilitychange", handleVisibility);
      window.removeEventListener("focus", handleActivity);
      window.removeEventListener("pointerdown", handleActivity);
      window.removeEventListener("wheel", handleActivity);
    };
  }, [nativeRequested, connected, agentConnected, markRemoteActivity, startStream, stopStream]);

  useEffect(() => {
    if (!lastFrameObservation) return undefined;
    const timer = window.setInterval(() => {
      setFrameAgeTick((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [lastFrameObservation]);

  const frameAgeText = frameObservationText(lastFrameObservation, performance.now());

  const getRemoteCoordinates = useCallback((event) => {
    const img = imgRef.current;
    if (!img || !effectiveRemoteResolution.width || !effectiveRemoteResolution.height) return null;

    const rect = img.getBoundingClientRect();
    const px = clamp((event.clientX - rect.left) / rect.width, 0, 1);
    const py = clamp((event.clientY - rect.top) / rect.height, 0, 1);

    return {
      x: Math.round(px * effectiveRemoteResolution.width),
      y: Math.round(py * effectiveRemoteResolution.height),
    };
  }, [effectiveRemoteResolution]);

  const focusRemoteDesktop = useCallback(() => {
    try {
      containerRef.current?.focus();
    } catch {}
  }, []);

  const sendMouseEvent = useCallback((event, action, extra = {}) => {
    if (!canControl) return;
    pointerMoves.flush();
    markRemoteActivity();
    const pos = getRemoteCoordinates(event);
    if (!pos) return;

    send({
      type: "mouse",
      action,
      ...pos,
      ...extra,
    });
  }, [canControl, getRemoteCoordinates, markRemoteActivity, pointerMoves, send]);

  const handleMouseDown = useCallback((event) => {
    if (!canControl) return;
    event.preventDefault();
    event.stopPropagation();
    focusRemoteDesktop();

    const button = event.button === 2 ? 3 : 1;
    mouseDownRef.current = button === 1;

    sendMouseEvent(event, "down", { button });
  }, [canControl, focusRemoteDesktop, sendMouseEvent]);

  const handleMouseUp = useCallback((event) => {
    if (!canControl) return;
    event.preventDefault();
    event.stopPropagation();

    const button = event.button === 2 ? 3 : 1;
    sendMouseEvent(event, "up", { button });

    if (button === 1) {
      mouseDownRef.current = false;
    }
  }, [canControl, sendMouseEvent]);

  const handleDoubleClick = useCallback((event) => {
    if (!canControl) return;
    event.preventDefault();
    event.stopPropagation();
    sendMouseEvent(event, "double_click");
  }, [canControl, sendMouseEvent]);

  const handleContextMenu = useCallback((event) => {
    event.preventDefault();
    if (!canControl) return;
    event.stopPropagation();
    sendMouseEvent(event, "right_click");
  }, [canControl, sendMouseEvent]);

  const handleMouseMove = useCallback((event) => {
    if (!canControl) return;
    markRemoteActivity();
    const pos = getRemoteCoordinates(event);
    if (!pos) return;

    pointerMoves.move({
      type: "mouse",
      action: "move",
      ...pos,
      dragging: mouseDownRef.current,
    }, mouseDownRef.current ? 20 : 33);
  }, [canControl, getRemoteCoordinates, markRemoteActivity, pointerMoves]);

  const handleMouseLeave = useCallback((event) => {
    if (!canControl) return;
    pointerMoves.flush();
    if (!mouseDownRef.current) return;

    // Hvis musen forlader billedet mens venstre knap er nede, slipper vi den
    // på klienten, så et vindue ikke bliver ved med at hænge fast.
    sendMouseEvent(event, "up", { button: 1 });
    mouseDownRef.current = false;
  }, [canControl, pointerMoves, sendMouseEvent]);

  const handleWheel = useCallback((event) => {
    if (!canControl) return;
    pointerMoves.flush();
    markRemoteActivity();
    event.preventDefault();
    send({
      type: "mouse",
      action: "scroll",
      delta: event.deltaY < 0 ? 3 : -3,
    });
  }, [canControl, markRemoteActivity, pointerMoves, send]);

  useEffect(() => {
    const image = imgRef.current;
    if (!image) return undefined;
    image.addEventListener("wheel", handleWheel, { passive: false });
    return () => image.removeEventListener("wheel", handleWheel);
  }, [handleWheel, hasRemoteFrame]);

  const sendShout = useCallback(() => {
    const message = shoutText.trim();
    if (!message || shoutSending || shoutAckTimerRef.current) return;

    if (!canControl) {
      setError("Shout out kan ikke sendes endnu: remote desktop er ikke klar.");
      return;
    }

    setError("");
    setShoutSending(true);

    const requestId = shoutCorrelationRef.current
      ? Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, "0")).join("")
      : null;
    shoutCompletionIdRef.current = null;
    shoutRequestIdRef.current = requestId;
    const ok = send({
      type: "shout",
      text: message,
      duration: 8,
      ...(requestId ? { request_id: requestId } : {}),
    });

    if (!ok) {
      shoutRequestIdRef.current = null;
      setShoutSending(false);
      setError("Shout out kunne ikke sendes: WebSocket er ikke forbundet.");
      return;
    }

    // Preserve the draft until the existing agent acknowledgement arrives.
    shoutAckTimerRef.current = window.setTimeout(() => {
      setShoutSending(false);
      setError("Shout out blev sendt, men klient-agenten kvitterede ikke. Tjek klientloggen.");
      shoutAckTimerRef.current = null;
      shoutRequestIdRef.current = null;
    }, requestId ? 12000 : 6000);
  }, [canControl, send, shoutSending, shoutText]);


  const getTransferFileKey = useCallback((file) => {
    return [file?.name || "", file?.size || 0, file?.lastModified || 0].join("::");
  }, []);

  const selectTransferFiles = useCallback((filesLike) => {
    const incomingFiles = Array.from(filesLike || []).filter(Boolean);
    if (!incomingFiles.length) return;

    setTransferError("");
    setTransferStatus("");

    setTransferProgress(null);
    setTransferFiles((prevFiles) => {
      const existingKeys = new Set(Array.from(prevFiles || []).map(getTransferFileKey));
      const nextFiles = [...(prevFiles || [])];
      let skippedDuplicates = 0;

      incomingFiles.forEach((file) => {
        const key = getTransferFileKey(file);
        if (existingKeys.has(key)) {
          skippedDuplicates += 1;
          return;
        }
        existingKeys.add(key);
        nextFiles.push(file);
      });

      const totalSize = sumFileSizes(nextFiles);
      if (totalSize > UPLOAD_TOTAL_LIMIT_BYTES) {
        setTransferError(`Samlet upload er for stor. Maksimum er ${formatBytes(UPLOAD_TOTAL_LIMIT_BYTES)} i alt.`);
      } else if (nextFiles.length) {
        const duplicateText = skippedDuplicates ? ` · ${skippedDuplicates} dublet(ter) sprunget over` : "";
        setTransferStatus(`${nextFiles.length} fil(er) i uploadlisten · ${formatBytes(totalSize)} / ${formatBytes(UPLOAD_TOTAL_LIMIT_BYTES)}${duplicateText}`);
      }

      return nextFiles;
    });
  }, [getTransferFileKey, setTransferStatus]);

  const removeTransferFileAt = useCallback((indexToRemove) => {
    setTransferFiles((prevFiles) => Array.from(prevFiles || []).filter((_, index) => index !== indexToRemove));
    setTransferError("");
    setTransferStatus("");
    setTransferProgress(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }, []);

  const clearTransferFiles = useCallback(() => {
    setTransferFiles([]);
    setTransferStatus("");
    setTransferError("");
    setTransferProgress(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }, []);

  const handleUploadDrop = useCallback((event) => {
    event.preventDefault();
    event.stopPropagation();
    dragCounterRef.current = 0;
    setDragOverUpload(false);

    if (!canControl || transferUploading) return;

    const files = event.dataTransfer?.files;
    if (!files || !files.length) return;
    selectTransferFiles(files);
  }, [canControl, selectTransferFiles, transferUploading]);

  const handleUploadDragEnter = useCallback((event) => {
    event.preventDefault();
    event.stopPropagation();
    if (!canControl || transferUploading) return;
    dragCounterRef.current += 1;
    setDragOverUpload(true);
  }, [canControl, transferUploading]);

  const handleUploadDragOver = useCallback((event) => {
    event.preventDefault();
    event.stopPropagation();
    if (!canControl || transferUploading) return;
    setDragOverUpload(true);
  }, [canControl, transferUploading]);

  const handleUploadDragLeave = useCallback((event) => {
    event.preventDefault();
    event.stopPropagation();
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1);
    if (dragCounterRef.current === 0) {
      setDragOverUpload(false);
    }
  }, []);


  const uploadFilesToClient = useCallback(async (conflictStrategiesByIndex = {}) => {
    const originalFiles = Array.from(transferFiles || []);
    if (!originalFiles.length || transferUploading) return;

    if (!canControl) {
      setTransferError("Filoverførsel kan ikke starte endnu: remote desktop er ikke klar.");
      return;
    }

    const filesWithStrategies = originalFiles.map((file, index) => ({
      file,
      index,
      strategy: conflictStrategiesByIndex[index] || "keep_both",
    }));

    const filesToUpload = filesWithStrategies.filter((item) => item.strategy !== "skip");

    if (!filesToUpload.length) {
      clearTransferFiles();
      setTransferStatus("Ingen filer blev uploadet — konflikter blev sprunget over.");
      return;
    }

    const totalSize = sumFileSizes(filesToUpload.map((item) => item.file));
    if (totalSize > UPLOAD_TOTAL_LIMIT_BYTES) {
      setTransferError(`Samlet upload er for stor. Maksimum er ${formatBytes(UPLOAD_TOTAL_LIMIT_BYTES)} i alt.`);
      return;
    }

    const formData = new FormData();
    formData.append("session_id", sessionId);
    formData.append("destination_path", fileBrowserPathRef.current || "");
    formData.append("conflict_strategies_json", JSON.stringify(filesToUpload.map((item) => item.strategy)));
    filesToUpload.forEach(({ file }) => formData.append("files", file));

    setTransferUploading(true);
    setTransferError("");
    setTransferProgress({ loaded: 0, total: totalSize || null, percent: 0 });
    setTransferStatus(`Uploader ${filesToUpload.length} fil(er) til aktuel mappe${fileBrowserDisplayPath ? `: ${fileBrowserDisplayPath}` : ""}...`);

    try {
      const data = await xhrUploadFormData(
        buildRemoteDesktopUploadMultipleUrl(apiUrl, clientId),
        formData,
        {
          headers: authHeaders(),
          onProgress: (progress) => {
            setTransferProgress(progress);
            const transferred = formatBytes(progress.loaded);
            const total = progress.total ? formatBytes(progress.total) : formatBytes(totalSize);
            const percentText = progress.percent !== null ? ` · ${progress.percent}%` : "";
            setTransferStatus(`Uploader ${filesToUpload.length} fil(er) · ${transferred} / ${total}${percentText}`);
          },
        }
      );

      const expectedCount = Number(data?.count || filesToUpload.length || 1);
      setTransferUploading(false);
      setTransferProgress({ loaded: totalSize, total: totalSize, percent: 100 });
      setTransferFiles([]);
      if (fileInputRef.current) fileInputRef.current.value = "";
      setTransferStatus("");
      setFileOperationStatus(data?.message || `${expectedCount} fil(er) uploadet til klienten.`);
      send({
        type: "file_list_request",
        path: data?.destination_path ?? fileBrowserPathRef.current ?? "",
        show_hidden: fileBrowserShowHiddenRef.current,
      });
      window.setTimeout(() => setTransferProgress(null), 1200);
    } catch (err) {
      setTransferUploading(false);
      setTransferProgress(null);
      setTransferStatus("");
      setTransferError(err?.message || "Upload fejlede");
    }
  }, [canControl, clearTransferFiles, clientId, fileBrowserDisplayPath, send, sessionId, setTransferStatus, transferFiles, transferUploading]);

  const beginUploadFilesToClient = useCallback((conflictStrategiesByIndex = {}) => {
    if (!Array.from(transferFiles || []).length || transferUploading) return;

    // Ingen konflikt-dialog: eventuelle konflikter håndteres fra uploadlisten.
    // Default er stadig keep_both, så eksisterende filer beskyttes.
    uploadFilesToClient(conflictStrategiesByIndex || {});
  }, [transferFiles, transferUploading, uploadFilesToClient]);


  const requestFileList = useCallback((path = fileBrowserPath, showHidden = fileBrowserShowHiddenRef.current) => {
    if (!canControl) {
      setFileBrowserError("Filbrowser kan ikke læses endnu: remote desktop er ikke klar.");
      return;
    }
    fileBrowserShowHiddenRef.current = !!showHidden;
    setFileBrowserShowHidden(!!showHidden);
    setFileBrowserLoading(true);
    setFileBrowserError("");
    setFileOperationStatus("");
    send({ type: "file_list_request", path: path || "", show_hidden: !!showHidden });
  }, [canControl, fileBrowserPath, send]);

  const requestFileDownload = useCallback((entry) => {
    if (!canControl || !entry) return;
    if (entry.is_dir) {
      setFileBrowserError("Mappedownload understøttes ikke af Remote Desktop v2-filområdet.");
      return;
    }
    setFileBrowserError("");
    setFileDownloadingPath(entry.relative_path || "");
    setFileDownloadProgress(null);
    setFileDownloadStatus(`Forbereder download: ${entry.name}`);
    const ok = send({ type: "file_download_request", path: entry.relative_path || "" });
    if (!ok) {
      setFileDownloadingPath("");
      setFileDownloadStatus("");
      setFileBrowserError("Kunne ikke sende download-request til klient-agenten.");
    }
  }, [canControl, send]);

  const selectedPathSet = useMemo(() => new Set(selectedFilePaths), [selectedFilePaths]);

  const toggleFileSelection = useCallback((entry) => {
    const path = entry?.relative_path || "";
    if (!path) return;
    setSelectedFilePaths((prev) => (
      prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path]
    ));
  }, []);

  const requestSelectedDelete = useCallback(() => {
    const paths = selectedFilePaths.filter(Boolean);
    if (!canControl || fileOperationBusy || !paths.length) return;
    const okConfirm = window.confirm(`Er du sikker på, at du vil slette ${paths.length} valgte element(er) permanent?`);
    if (!okConfirm) return;

    pendingDeleteCountRef.current = paths.length;
    pendingDeleteTotalRef.current = paths.length;
    pendingDeleteErrorsRef.current = [];
    setFileBrowserError("");
    setFileOperationStatus(`Sletter ${paths.length} valgte element(er) permanent...`);
    setFileOperationBusy(true);

    let sent = 0;
    paths.forEach((path) => {
      const ok = send({ type: "file_delete_request", path });
      if (ok) sent += 1;
    });

    if (sent !== paths.length) {
      pendingDeleteCountRef.current = sent;
      pendingDeleteTotalRef.current = sent;
      if (sent === 0) {
        setFileOperationBusy(false);
        pendingDeleteTotalRef.current = 0;
        setFileOperationStatus("");
        setFileBrowserError("Kunne ikke sende slette-request til klient-agenten.");
      } else {
        pendingDeleteErrorsRef.current.push("Nogle slet-requests kunne ikke sendes.");
      }
    }
  }, [canControl, fileOperationBusy, selectedFilePaths, send]);


  const requestCreateFolder = useCallback(() => {
    if (!canControl || fileOperationBusy) return;
    const name = window.prompt("Navn på ny mappe:");
    if (!name || !name.trim()) return;
    setFileBrowserError("");
    setFileOperationStatus("Opretter mappe...");
    setFileOperationBusy(true);
    const ok = send({ type: "file_mkdir_request", path: fileBrowserPathRef.current || "", name: name.trim() });
    if (!ok) {
      setFileOperationBusy(false);
      setFileOperationStatus("");
      setFileBrowserError("Kunne ikke sende opret-mappe request til klient-agenten.");
    }
  }, [canControl, fileOperationBusy, send]);

  const requestRenameEntry = useCallback((entry, explicitName = null) => {
    if (!canControl || fileOperationBusy || !entry) return;
    const rawName = explicitName !== null && explicitName !== undefined
      ? String(explicitName)
      : window.prompt("Nyt navn:", entry.name || "");
    const nextName = String(rawName || "").trim();
    if (!nextName || nextName === entry.name) return;
    setFileBrowserError("");
    setFileOperationStatus(`Omdøber ${entry.name}...`);
    setFileOperationBusy(true);
    const ok = send({ type: "file_rename_request", path: entry.relative_path || "", new_name: nextName });
    if (!ok) {
      setFileOperationBusy(false);
      setFileOperationStatus("");
      setFileBrowserError("Kunne ikke sende omdøb request til klient-agenten.");
    }
  }, [canControl, fileOperationBusy, send]);

  const requestDeleteEntry = useCallback((entry) => {
    if (!canControl || fileOperationBusy || !entry) return;
    const label = entry.is_dir ? "mappen" : "filen";
    const okConfirm = window.confirm(`Er du sikker på, at du vil slette ${label} "${entry.name}" permanent?`);
    if (!okConfirm) return;
    setFileBrowserError("");
    setFileOperationStatus(`Sletter ${entry.name} permanent...`);
    setFileOperationBusy(true);
    const ok = send({ type: "file_delete_request", path: entry.relative_path || "" });
    if (!ok) {
      setFileOperationBusy(false);
      setFileOperationStatus("");
      setFileBrowserError("Kunne ikke sende slette-request til klient-agenten.");
    }
  }, [canControl, fileOperationBusy, send]);
  const requestMoveEntries = useCallback((paths, destinationEntry) => {
    const selectedPaths = Array.from(paths || []).map((path) => String(path || "").trim()).filter(Boolean);
    const destinationPath = String(destinationEntry?.relative_path || destinationEntry || "").trim();
    if (!canControl || fileOperationBusy || !selectedPaths.length || !destinationPath) return;

    setFileBrowserError("");
    setFileOperationStatus(`Flytter ${selectedPaths.length} element(er)...`);
    setFileOperationBusy(true);

    const ok = send({
      type: "file_move_request",
      paths: selectedPaths,
      destination_path: destinationPath,
    });

    if (!ok) {
      setFileOperationBusy(false);
      setFileOperationStatus("");
      setFileBrowserError("Kunne ikke sende flyt-request til klient-agenten.");
    }
  }, [canControl, fileOperationBusy, send]);

  const requestFullscreen = useCallback(() => {
    const el = nativeRdpModeRef.current
      ? document.querySelector('iframe[title="ClientFlow Remote Desktop"]')
      : containerRef.current;
    if (el?.requestFullscreen) el.requestFullscreen();
  }, []);

  const handleRemoteKeyDown = useCallback((event) => {
    if (!keyboardEnabled || !canControl) return;
    markRemoteActivity();

    const targetTag = String(event.target?.tagName || "").toLowerCase();
    if (["input", "textarea", "select"].includes(targetTag)) return;

    // Remote keyboard capture owns supported keys while enabled. Unsupported
    // browser/system keys are intentionally swallowed instead of reaching the
    // fixed-function input broker.
    event.preventDefault();
    event.stopPropagation();

    const action = getRemoteKeyboardAction(event, keyboardMode);
    if (!action) return;

    send(action);
  }, [keyboardEnabled, canControl, keyboardMode, markRemoteActivity, send]);

  const remoteScreenPanel = nativeRdpMode ? (
    <NativeRdpViewer
      key={`${clientId}:${sessionId || "pending"}:${agentConnected ? "online" : "offline"}`}
      clientId={clientId}
      sessionId={connected && agentConnected ? sessionId : null}
      requestAutologin={send}
      autologinMessage={nativeRdpAutologinMessage}
      desired={nativeDesktopWanted}
      onDesiredChange={setNativeDesktopWanted}
      idleStopped={idleStopped}
      idleWarningOpen={Boolean(idleWarning)}
      confirmedDisplay={confirmedDisplay?.clientId === Number(clientId) ? confirmedDisplay : null}
    />
  ) : (
    <Stack spacing={1.2} sx={{ minWidth: 0 }}>
      <Paper
        ref={containerRef}
        elevation={0}
        tabIndex={0}
        onKeyDown={handleRemoteKeyDown}
        onClick={focusRemoteDesktop}
        sx={{
          bgcolor: "rgba(2,6,23,0.92)",
          p: { xs: 1, md: 1.35 },
          borderRadius: 2,
          overflow: "auto",
          minHeight: { xs: 360, md: 560 },
          border: "1px solid rgba(148,163,184,0.30)",
          boxShadow: "0 24px 80px rgba(0,0,0,0.28)",
          outline: keyboardEnabled ? "2px solid" : "none",
          outlineColor: keyboardEnabled ? "primary.main" : "transparent",
        }}
      >
        {!hasRemoteFrame ? (
          <Box
            sx={{
              width: "100%",
              aspectRatio: effectiveRemoteAspectRatio,
              minHeight: { xs: 260, md: 420 },
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              color: "white",
              bgcolor: "rgba(0,0,0,0.55)",
              borderRadius: 2,
            }}
          >
            <Stack spacing={2} sx={{
              alignItems: "center"
            }}>
              <CircularProgress color="inherit" />
              <Typography>{status}</Typography>
              <Typography variant="body2" sx={{ opacity: 0.75 }}>
                Forventet skærmstørrelse: {effectiveRemoteResolutionText} · stream: {remoteCaptureResolutionText}
              </Typography>
            </Stack>
          </Box>
        ) : (
          <Box sx={{ display: "flex", justifyContent: "center", alignItems: "flex-start", width: "100%" }}>
            <Tooltip title="Venstreklik, højreklik og scroll sendes til klienten">
              <Box
                sx={{
                  width: "100%",
                  maxWidth: effectiveRemoteResolution.width ? `${effectiveRemoteResolution.width}px` : "100%",
                  aspectRatio: effectiveRemoteAspectRatio,
                  bgcolor: "#000",
                  borderRadius: 1,
                  overflow: "hidden",
                }}
              >
                <Box
                  component="img"
                  ref={imgRef}
                  alt="Remote desktop"
                  onLoad={() => {
                    if (!frameTimingRef.current.imageLoaded()) return;
                    const at = performance.now();
                    if (at - lastTimingUiAtRef.current >= 1000) {
                      lastTimingUiAtRef.current = at;
                      setBrowserFrameTiming(frameTimingRef.current.snapshot());
                    }
                  }}
                  onMouseDown={handleMouseDown}
                  onMouseUp={handleMouseUp}
                  onDoubleClick={handleDoubleClick}
                  onContextMenu={handleContextMenu}
                  onMouseMove={handleMouseMove}
                  onMouseLeave={handleMouseLeave}
                  sx={{
                    width: "100%",
                    height: "100%",
                    objectFit: "contain",
                    cursor: canControl ? "crosshair" : "not-allowed",
                    userSelect: "none",
                    touchAction: "none",
                    display: "block",
                  }}
                  draggable={false}
                />
              </Box>
            </Tooltip>
          </Box>
        )}
      </Paper>

      <Stack direction={{ xs: "column", md: "row" }} spacing={1.2} sx={{
        alignItems: { xs: "stretch", md: "center" }
      }}>
        <Typography
          variant="body2"
          sx={{
            color: "text.secondary",
            flex: 1
          }}>
          {status}
          {` · ${effectiveRemoteResolutionText}`}
          {frameAgeText ? ` · ${frameAgeText}` : ""}
        </Typography>
        {transportMode && <Chip size="small" color={transportMode === "https_long_poll" ? "warning" : "success"}
          variant="outlined" label={transportMode === "https_long_poll" ? "HTTPS-fallback" : "WebSocket"} />}
        {roundTripMs !== null && <Tooltip title="Browser → backend → browser. Omfatter ikke inputbehandling eller billedoptagelse på klienten.">
          <Chip size="small" variant="outlined" label={`Transport RTT ${roundTripMs} ms`} />
        </Tooltip>}
        {browserFrameTiming?.samples >= 3 && (
          <Tooltip title="Kun lokalt i browseren: fra modtaget JPEG til billedets load-hændelse. Inkluderer RAF-kø og billedindlæsning, men IKKE klientcapture, netværksforsinkelsen før browseren eller skærmens faktiske scan-out. Ikke en mus-til-billede-måling.">
            <Chip size="small" variant="outlined"
              label={`Browser frame p50 ${browserFrameTiming.browserP50Ms} ms · p95 ${browserFrameTiming.browserP95Ms} ms · sprunget over ${browserFrameTiming.replaced}`} />
          </Tooltip>
        )}
        {transportMode === "https_long_poll" && (() => {
          const stats = wsRef.current?.getDiagnostics?.();
          return stats ? <Typography variant="caption" color="text.secondary">
            HTTPS-inputkø: {stats.pending}{stats.sending ? " + 1 aktiv" : ""}
            {stats.lastSendDurationMs !== null ? ` · sidste send ${stats.lastSendDurationMs} ms` : ""}
            {stats.lastPollDurationMs !== null ? ` · sidste poll ${stats.lastPollDurationMs} ms` : ""}
            {` · musebevægelser samlet ${stats.replacedMoves}`}
          </Typography> : null;
        })()}
        <Button onClick={startStream} disabled={!connected || !agentConnected} variant="outlined">
          Start stream
        </Button>
        <Button onClick={stopStream} disabled={!connected || !agentConnected} variant="outlined" color="inherit">
          Stop stream
        </Button>
      </Stack>
    </Stack>
  );

  const clientName = client?.name || client?.client_name || client?.hostname || client?.display_name || `Klient ${clientId || ""}`.trim();
  const clientOrganizationId = client?.organization_id ?? client?.organizationId ?? client?.organization?.id ?? null;
  const organizationFromList = Array.isArray(organizations)
    ? organizations.find((org) => String(org?.organization_id ?? org?.id ?? "") === String(clientOrganizationId ?? ""))
    : null;
  const organizationName =
    client?.organization?.name ||
    client?.organization_name ||
    client?.org_name ||
    client?.organisation ||
    organizationFromList?.name ||
    (clientOrganizationId ? `Organisation #${clientOrganizationId}` : "Ukendt organisation");
  const clientLocation = client?.locality || client?.location || client?.address || "Ikke angivet";

  if (!nativeAdmissionReady) {
    return (
      <Container maxWidth="xl" sx={{ py: 2 }}>
        <Stack direction="row" spacing={1.5} alignItems="center">
          {nativeAdmission?.clientId === Number(clientId) && nativeAdmission.failed
            ? <Typography color="error">{error || "Remote Desktop-adgang kunne ikke kontrolleres."}</Typography>
            : <><CircularProgress size={20} /><Typography>Kontrollerer Remote Desktop-adgang …</Typography></>}
        </Stack>
      </Container>
    );
  }

  return (
    <Container maxWidth={nativeRequested ? false : "xl"} sx={{ py: { xs: 1.25, md: 2 }, color: "#f8fafc", ...(nativeRequested ? { bgcolor: "#020617", minHeight: "100vh" } : {}) }}>
      <Stack spacing={1.5}>
        {nativeRequested ? (
          <Paper elevation={0} sx={{ px: { xs: 1.5, md: 2.5 }, py: { xs: 1.25, md: 1.6 }, bgcolor: "rgba(15,23,42,0.88)", border: "1px solid rgba(148,163,184,0.30)", borderRadius: 2 }}>
            <Stack direction={{ xs: "column", md: "row" }} spacing={1.25} alignItems={{ xs: "stretch", md: "center" }}>
              <Stack direction="row" spacing={1.2} sx={{ alignItems: "center", flex: 1, minWidth: 0 }}>
                <Box sx={{ width: 42, height: 42, borderRadius: 1.5, bgcolor: "rgba(37,99,235,0.20)", border: "1px solid rgba(96,165,250,0.30)", display: "grid", placeItems: "center", flex: "0 0 auto" }}><MonitorIcon /></Box>
                <Box sx={{ minWidth: 0 }}>
                  <Typography variant="h6" sx={{ fontWeight: 950, lineHeight: 1.12 }}>Remote Desktop</Typography>
                  <Typography variant="body2" sx={{ color: "rgba(226,232,240,0.72)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={String(clientName)}>{clientName}</Typography>
                  <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", mt: 0.8 }}>
                    <Chip size="small" label={`Organisation: ${organizationName}`} variant="outlined" sx={compactDarkChipSx("neutral")} />
                    <Chip size="small" label={`Klient ID: ${clientId || "Ukendt"}`} variant="outlined" sx={compactDarkChipSx("neutral")} />
                    <Chip size="small" label={`Lokalitet: ${clientLocation}`} variant="outlined" sx={compactDarkChipSx("neutral")} />
                  </Stack>
                </Box>
              </Stack>
              <Stack direction="row" spacing={0.75} alignItems="center">
                <Stack spacing={0.5} alignItems="flex-start">
                  <Chip size="small" label={canControl ? "Klient tilgængelig" : "Venter på klient"} sx={compactDarkChipSx(canControl ? "success" : "neutral")} />
                  {canControl && nativeDesktopWanted && !idleStopped && nativeTransport?.session_id === sessionId && (
                    <Tooltip title={`Browser → Render: ${nativeTransport.browser.toUpperCase()} · Render → ClientFlow: ${nativeTransport.agent.toUpperCase()}`}>
                      <Chip size="small" variant="outlined" label={`${nativeTransport.browser.toUpperCase()} / ${nativeTransport.agent.toUpperCase()}`} sx={compactDarkChipSx("neutral")} />
                    </Tooltip>
                  )}
                </Stack>
                {(!canControl || idleStopped) && <Button size="small" variant="outlined" onClick={() => {
                  idleStoppedRef.current = false;
                  setIdleStopped(false);
                  setNativeDesktopWanted(true);
                  void connect();
                }} disabled={!window.crossOriginIsolated}>{idleStopped ? "Forbind" : "Genforbind"}</Button>}
              </Stack>
            </Stack>
          </Paper>
        ) : <>
        <Stack direction={{ xs: "column", md: "row" }} spacing={1.2} sx={{
          alignItems: { xs: "stretch", md: "center" }
        }}>
          <Typography variant="h5" sx={{ flex: 1, fontWeight: 800 }}>
            Remote Desktop
          </Typography>

          {!nativeRequested && <><Chip label={connected ? "Browser forbundet" : "Browser ikke forbundet"} sx={compactDarkChipSx(connected ? "success" : "neutral")} />
          <Chip label={agentConnected ? "Klient-agent forbundet" : "Venter på klient-agent"} sx={compactDarkChipSx(agentConnected ? "success" : "warning")} /></>}

          {nativeRequested && <Chip label={canControl ? "Klar" : "Ikke forbundet"} sx={compactDarkChipSx(canControl ? "success" : "neutral")} />}
          {!nativeRequested && <>
          <Button onClick={connect} startIcon={<RefreshIcon />} variant="outlined">Genforbind</Button>
          <Button onClick={requestFullscreen} startIcon={<FullscreenIcon />} variant="outlined">Fuld skærm</Button>
          <Button
            disabled={!canControl}
            onClick={() => {
              setKeyboardEnabled((prev) => !prev);
              setTimeout(focusRemoteDesktop, 50);
            }}
            startIcon={<KeyboardIcon />}
            variant={keyboardEnabled ? "contained" : "outlined"}
            color={keyboardEnabled ? "success" : "inherit"}
          >
            {keyboardEnabled ? "Tastatur aktivt" : "Aktivér tastatur"}
          </Button>
          <Tooltip title="Oversæt Mac-genveje til Ubuntu. Printable Option/AltGr-tegn sendes fortsat som Unicode-tekst.">
            <Button
              onClick={() => {
                setKeyboardMode((prev) =>
                  prev === REMOTE_KEYBOARD_MODE_MAC
                    ? REMOTE_KEYBOARD_MODE_STANDARD
                    : REMOTE_KEYBOARD_MODE_MAC
                );
                setTimeout(focusRemoteDesktop, 50);
              }}
              variant={keyboardMode === REMOTE_KEYBOARD_MODE_MAC ? "contained" : "outlined"}
              color={keyboardMode === REMOTE_KEYBOARD_MODE_MAC ? "secondary" : "inherit"}
            >
              {keyboardMode === REMOTE_KEYBOARD_MODE_MAC
                ? "Mac → Ubuntu: Til"
                : "Mac → Ubuntu: Fra"}
            </Button>
          </Tooltip>
          </>}
        </Stack>

        <Paper
          elevation={0}
          sx={{
            p: { xs: 1.25, md: 1.5 },
            borderRadius: 2,
            bgcolor: "rgba(15,23,42,0.58)",
            border: "1px solid rgba(148,163,184,0.14)",
          }}
        >
          <Stack direction={{ xs: "column", md: "row" }} spacing={1.2} sx={{
            alignItems: { xs: "stretch", md: "center" }
          }}>
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography variant="h6" sx={{ fontWeight: 950, lineHeight: 1.1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={clientName}>
                {clientName}
              </Typography>
            </Box>
            <Stack direction="row" spacing={0.75} sx={{ flexWrap: "wrap", rowGap: 0.75 }}>
              <Chip label={`Organisation: ${organizationName}`} sx={compactDarkChipSx("neutral")} />
              {!nativeRequested && <Chip label={`ID: ${clientId || "Ukendt"}`} sx={compactDarkChipSx("neutral")} />}
              <Chip label={`Lokation: ${clientLocation}`} sx={compactDarkChipSx("neutral")} />
            </Stack>
          </Stack>
        </Paper>
        </>}

        <Paper
          elevation={0}
          sx={{
            p: 0.6,
            borderRadius: 2,
            bgcolor: "rgba(15,23,42,0.58)",
            border: "1px solid rgba(148,163,184,0.14)",
            display: "flex",
            gap: 0.6,
            flexWrap: "wrap",
          }}
        >
          <Button
            variant={activeTab === "desktop" ? "contained" : "text"}
            color={activeTab === "desktop" ? "primary" : "inherit"}
            onClick={() => setActiveTab("desktop")}
            startIcon={<MonitorIcon />}
            aria-pressed={activeTab === "desktop"}
            sx={{ minHeight: 36, textTransform: "none", fontWeight: 700, px: 2 }}
          >
            Remote Desktop
          </Button>
          <Button
            variant={activeTab === "files" ? "contained" : "text"}
            color={activeTab === "files" ? "primary" : "inherit"}
            onClick={() => setActiveTab("files")}
            startIcon={<FolderOutlinedIcon />}
            aria-pressed={activeTab === "files"}
            sx={{ minHeight: 36, textTransform: "none", fontWeight: 700, px: 2 }}
          >
            Filer
          </Button>
          <Button
            variant="outlined"
            color="warning"
            startIcon={<CampaignOutlinedIcon />}
            disabled={!canControl || shoutSending}
            onClick={() => setShoutOpen(true)}
            aria-haspopup="dialog"
            aria-expanded={shoutOpen}
            sx={{ ml: "auto", minHeight: 36, textTransform: "none", fontWeight: 700, px: 2 }}
          >
            Shout out
          </Button>
        </Paper>

        <Dialog
          open={shoutOpen}
          onClose={() => { if (!shoutSending) { setShoutOpen(false); setShoutText(""); } }}
          disableEscapeKeyDown={shoutSending}
          container={() => document.fullscreenElement || document.body}
          aria-labelledby="remote-shout-title"
          fullWidth
          maxWidth="sm"
        >
          <DialogTitle id="remote-shout-title">Shout out</DialogTitle>
          <DialogContent>
            <TextField
              autoFocus
              label="Besked"
              value={shoutText}
              onChange={(e) => setShoutText(e.target.value)}
              disabled={!canControl || shoutSending}
              fullWidth
              margin="dense"
              onKeyDown={(e) => {
                e.stopPropagation();
                if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  sendShout();
                }
              }}
              slotProps={{ htmlInput: { maxLength: 120 } }}
            />
          </DialogContent>
          <DialogActions>
            <Button
              color="inherit"
              disabled={shoutSending}
              onClick={() => { setShoutOpen(false); setShoutText(""); }}
            >Annuller</Button>
            <Button
              variant="contained"
              color="warning"
              disabled={!canControl || !shoutText.trim() || shoutSending}
              onClick={sendShout}
            >
              {shoutSending ? <CircularProgress size={18} color="inherit" aria-label="Sender" /> : "Send"}
            </Button>
          </DialogActions>
        </Dialog>

        {nativeRequested && idleStopped && (
          <Typography variant="body2" role="status">ClientFlow-forbindelsen er afsluttet på grund af inaktivitet.</Typography>
        )}
        {nativeRequested && <Dialog open={Boolean(idleWarning)} disableEscapeKeyDown
          container={() => document.fullscreenElement || document.body}
          PaperProps={{ sx: { bgcolor: "#0f172a", color: "#f8fafc" } }}>
          <DialogTitle>ClientFlow-forbindelsen udløber snart</DialogTitle>
          <DialogContent>
            <Typography variant="body2">Forbindelsen afsluttes automatisk på grund af inaktivitet.</Typography>
            <Typography variant="h4" textAlign="center" sx={{ mt: 2, fontVariantNumeric: "tabular-nums" }}>
              {String(Math.floor(idleSeconds / 60)).padStart(2, "0")}:{String(idleSeconds % 60).padStart(2, "0")}
            </Typography>
          </DialogContent>
          <DialogActions>
            <Button color="inherit" onClick={() => {
              markIdleStopped();
              try { wsRef.current?.close(); } catch {}
            }}>Afbryd</Button>
            <Button variant="contained" onClick={() => {
              if (idleWarning) send({ type: "native_rdp_user_activity", request_id: idleWarning.requestId });
            }}>Fortsæt session</Button>
          </DialogActions>
        </Dialog>}
        <AppSnackbar
          open={Boolean(actionMessage)}
          message={actionMessage}
          severity="success"
          onClose={() => setActionMessage("")}
        />
        <AppSnackbar
          open={Boolean(error)}
          message={error}
          severity="error"
          onClose={() => setError("")}
        />

        <Box sx={{ position: "relative", minWidth: 0 }}>
          {/* Preserve the native iframe and its session across local tab switches.
              Keep its layout dimensions: display:none would collapse SDL's viewport.
              Hidden controls must not receive focus or pointer input. */}
          {(nativeRequested || activeTab === "desktop") && (
            <Stack spacing={2}
              aria-hidden={activeTab !== "desktop" ? true : undefined}
              inert={activeTab !== "desktop" ? true : undefined}
              sx={activeTab !== "desktop" ? {
                position: "absolute", top: 0, left: 0, width: "100%",
                visibility: "hidden", pointerEvents: "none",
              } : { minWidth: 0 }}
            >
              {remoteScreenPanel}
            </Stack>
          )}
          {activeTab === "files" && (
          <RemoteDesktopFileManager
            canControl={canControl}
            fileInputRef={fileInputRef}
            dragOverUpload={dragOverUpload}
            fileBrowserPath={fileBrowserPath}
            fileBrowserDisplayPath={fileBrowserDisplayPath}
            fileBrowserParentPath={fileBrowserParentPath}
            fileBrowserShortcuts={fileBrowserShortcuts}
            fileBrowserEntries={fileBrowserEntries}
            fileBrowserLoading={fileBrowserLoading}
            fileBrowserShowHidden={fileBrowserShowHidden}
            fileBrowserError={fileBrowserError}
            fileDownloadStatus={fileDownloadStatus}
            fileDownloadProgress={fileDownloadProgress}
            fileDownloadingPath={fileDownloadingPath}
            fileOperationBusy={fileOperationBusy}
            fileOperationStatus={fileOperationStatus}
            selectedFilePaths={selectedFilePaths}
            selectedPathSet={selectedPathSet}
            transferFiles={transferFiles}
            transferUploading={transferUploading}
            transferProgress={transferProgress}
            transferStatus={transferStatus}
            transferError={transferError}
            uploadLimitBytes={UPLOAD_TOTAL_LIMIT_BYTES}
            onClearFileBrowserError={() => setFileBrowserError("")}
            onClearFileDownloadStatus={() => setFileDownloadStatus("")}
            onClearFileOperationStatus={() => setFileOperationStatus("")}
            onClearTransferError={() => setTransferError("")}
            onClearTransferStatus={() => setTransferStatus("")}
            onClearSelected={() => setSelectedFilePaths([])}
            onSetSelectedPaths={(paths) => setSelectedFilePaths(Array.isArray(paths) ? paths : [])}
            onRequestFileList={requestFileList}
            onRequestSelectedDelete={requestSelectedDelete}
            onRequestFileDownload={requestFileDownload}
            onRequestCreateFolder={requestCreateFolder}
            onRequestRenameEntry={requestRenameEntry}
            onRequestDeleteEntry={requestDeleteEntry}
            onRequestMoveEntries={requestMoveEntries}
            onToggleFileSelection={toggleFileSelection}
            onSelectTransferFiles={selectTransferFiles}
            onUploadFilesToClient={beginUploadFilesToClient}
            onClearTransferFiles={clearTransferFiles}
            onRemoveTransferFile={removeTransferFileAt}
            onUploadDrop={handleUploadDrop}
            onUploadDragEnter={handleUploadDragEnter}
            onUploadDragOver={handleUploadDragOver}
            onUploadDragLeave={handleUploadDragLeave}
          />
          )}
        </Box>

      </Stack>
    </Container>
  );
}
