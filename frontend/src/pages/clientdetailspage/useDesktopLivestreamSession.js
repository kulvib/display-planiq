import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createDesktopLivestreamSession } from "./livestreamBrowserTiming.mjs";

// A single wall-clock deadline, checked again when a throttled tab returns.
// Keep the independent mobile session unchanged.
export default function useDesktopLivestreamSession(enabled, identity, eligible, onRetire) {
  const owner = useRef(null);
  const latest = useRef({eligible,onRetire});
  latest.current = {eligible,onRetire};
  const [state,setState] = useState({identity:null,active:false,expired:false,revision:0});
  useEffect(() => {
    if (!enabled) {
      setState({identity:null,active:false,expired:false,revision:0});
      return undefined;
    }
    const model = createDesktopLivestreamSession();
    let timer = null, disposed = false;
    const sync = () => {
      if (disposed) return;
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
      const result = model.sync(document.visibilityState !== "hidden", latest.current.eligible);
      if (result.retire) latest.current.onRetire(result.retire);
      setState(old => old.identity === identity && old.active === result.active &&
        old.expired === result.expired && old.revision === result.revision ? old :
        {identity,active:result.active,expired:result.expired,revision:result.revision});
      if (result.nextAt !== null) timer = window.setTimeout(sync, Math.max(0,result.nextAt-Date.now()));
    };
    owner.current = {model,sync,identity};
    sync();
    document.addEventListener("visibilitychange",sync);
    window.addEventListener("focus",sync);
    window.addEventListener("pageshow",sync);
    return () => {
      disposed = true;
      if (timer !== null) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange",sync);
      window.removeEventListener("focus",sync);
      window.removeEventListener("pageshow",sync);
      if (owner.current?.model === model) owner.current = null;
    };
  },[enabled,identity]);
  useEffect(() => { owner.current?.sync(); },[eligible]);
  const canView = useCallback(revision => Boolean(owner.current?.identity === identity &&
    owner.current?.model.canView(revision)),[identity]);
  const viewerId = useCallback(() => owner.current.model.viewerId(),[]);
  const presenceSource = useCallback(() => owner.current.model.presenceSource(),[]);
  const restart = useCallback(() => {
    const current=owner.current;
    if (!current || current.identity !== identity ||
        !current.model.restart(document.visibilityState !== "hidden",latest.current.eligible)) return false;
    current.sync();
    return true;
  },[identity]);
  const current=enabled && state.identity===identity;
  const active=Boolean(current && state.active);
  const expired=Boolean(current && state.expired);
  const revision=current?state.revision:0;
  // Stable across unrelated player/status renders: consumers may depend on
  // the complete session without tearing down the viewer lease per frame.
  return useMemo(()=>({active,expired,revision,canView,viewerId,presenceSource,restart}),
    [active,expired,revision,canView,viewerId,presenceSource,restart]);
}
