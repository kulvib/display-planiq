// Restore keyboard/pointer focus only in the dedicated, admitted machine
// browser after its real fullscreen exit. Never synthesize an input event,
// infer a gesture result, or touch an ordinary operator's RD page.
const PANEL = "[data-clientflow-native-rdp-panel]";
const FRAME = 'iframe[title="ClientFlow Remote Desktop"]';
const VIEWER = "/native-rdp/viewer.html";

export function installQualificationRdpFocus(doc, view) {
  const page = new URL(doc.URL);
  if (page.protocol !== "http:" || page.hostname !== "localhost" ||
      !page.port || page.pathname !== "/qualification.html" ||
      page.username || page.password || page.search || page.hash ||
      !view.crossOriginIsolated) return () => {};

  const expected = new URL(VIEWER, page).href;
  let entered = null;
  let pending = null;
  let disposed = false;

  function target(panel) {
    try {
      if (doc.visibilityState !== "visible" || !panel?.isConnected) return null;
      const panels = doc.querySelectorAll(PANEL);
      const frames = doc.querySelectorAll(FRAME);
      if (panels.length !== 1 || panels[0] !== panel || frames.length !== 1 ||
          !panel.contains(frames[0])) return null;
      const frame = frames[0];
      if (!frame.isConnected || frame.getAttribute("src") !== VIEWER) return null;
      const inner = frame.contentDocument;
      if (!inner || inner.URL !== expected || inner.visibilityState !== "visible" ||
          inner.readyState !== "complete") return null;
      const canvases = inner.querySelectorAll("#viewport > canvas#canvas");
      if (canvases.length !== 1 || !canvases[0].isConnected ||
          canvases[0].tabIndex < 0 || !inner.getElementById("status")?.hidden) return null;
      return {panel, frame, inner, canvas:canvases[0]};
    } catch {
      return null; // Replaced or inaccessible frame: no focus transfer.
    }
  }

  function cancel() {
    if (pending !== null) view.cancelAnimationFrame(pending);
    pending = null;
  }

  function restore(saved) {
    if (disposed || doc.fullscreenElement !== null) return false;
    const current = target(saved.panel);
    if (!current || current.frame !== saved.frame || current.inner !== saved.inner ||
        current.canvas !== saved.canvas) return false;
    try {
      if (doc.activeElement !== current.frame ||
          current.inner.activeElement !== current.canvas ||
          !current.inner.hasFocus()) {
        current.canvas.focus({preventScroll:true});
      }
    } catch {
      return false;
    }
    return true;
  }

  function changed() {
    cancel();
    const fullscreen = doc.fullscreenElement;
    if (fullscreen !== null) {
      entered = target(fullscreen);
      return;
    }
    const saved = entered;
    entered = null;
    if (!saved || !restore(saved)) return;
    // Chromium can restore its pre-fullscreen control focus during exit.
    // Reconcile on at most the next two animation frames against the exact
    // same document/canvas. Do not retry on a new navigation or fullscreen.
    pending = view.requestAnimationFrame(() => {
      pending = null;
      if (!restore(saved)) return;
      pending = view.requestAnimationFrame(() => {
        pending = null;
        restore(saved);
      });
    });
  }

  doc.addEventListener("fullscreenchange", changed);
  return () => {
    if (disposed) return;
    disposed = true;
    entered = null;
    cancel();
    doc.removeEventListener("fullscreenchange", changed);
  };
}
