// Browser-only realtime subscription lifecycle. No database access, no shared
// timers and no background traffic after route-unmount or session logout.
export const REALTIME_RETRY_MIN_MS = 2_000;
export const REALTIME_RETRY_MAX_MS = 60_000;

export function realtimeRetryDelayMs(consecutiveFailures, error = null) {
  const failures = Math.max(1, Math.floor(Number(consecutiveFailures) || 1));
  const exponential = Math.min(
    REALTIME_RETRY_MAX_MS,
    REALTIME_RETRY_MIN_MS * 2 ** Math.min(failures - 1, 5),
  );
  const retryAfter = Number(error?.retryAfterSeconds);
  return Number.isFinite(retryAfter) && retryAfter > 0
    ? Math.min(REALTIME_RETRY_MAX_MS, Math.max(exponential, Math.ceil(retryAfter * 1000)))
    : exponential;
}

export function createRealtimeRequestScope(authSessionSignal) {
  const controller = new AbortController();
  const onLogout = () => controller.abort();
  if (authSessionSignal?.aborted) {
    controller.abort();
  } else {
    authSessionSignal?.addEventListener("abort", onLogout, { once: true });
  }
  return {
    signal: controller.signal,
    cancel() {
      controller.abort();
      authSessionSignal?.removeEventListener("abort", onLogout);
    },
  };
}

// Resolve false on abort; never leave a sleeping subscriber behind after logout.
export function waitForRealtimeRetry(delayMs, signal) {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve(false);
      return;
    }
    let timerId;
    const finish = () => {
      clearTimeout(timerId);
      signal?.removeEventListener("abort", onAbort);
      resolve(!signal?.aborted);
    };
    const onAbort = () => finish();
    signal?.addEventListener("abort", onAbort, { once: true });
    timerId = setTimeout(finish, Math.max(0, Number(delayMs) || 0));
  });
}


// All four consumers use the exact server contract. In particular zero is a
// valid generation after process restart, not a missing value. A wake is an
// invalidation, never an authoritative snapshot or permission to order.
export function readRealtimeCapability(value) {
  if (typeof value?.capability !== "string" || !value.capability.trim() ||
      !Number.isSafeInteger(value.generation) || value.generation < 0) {
    throw new Error("Ugyldig realtime-capability");
  }
  return { capability: value.capability, generation: value.generation };
}

export function readRealtimeWake(value, previous) {
  if (!Number.isSafeInteger(previous) || previous < 0 ||
      !Number.isSafeInteger(value?.generation) || value.generation < 0 ||
      typeof value.changed !== "boolean" ||
      value.changed !== (value.generation > previous)) {
    throw new Error("Ugyldig realtime-generation");
  }
  return { generation: value.generation, reset: value.generation < previous,
    changed: value.changed };
}

// Own exactly one visibility-scoped subscription. Re-showing creates a new
// scope, never resurrects an old capability. A cancelled callback cannot
// acquire the next scope. The caller retains the normal auth-session signal.
export function bindVisibleRealtime({ document, authSignal, run }) {
  let scope = null;
  let disposed = false;
  const stop = () => {
    scope?.cancel();
    scope = null;
  };
  const sync = () => {
    if (disposed || document.visibilityState === "hidden" || authSignal?.aborted) {
      stop();
      return;
    }
    if (scope) return;
    const owned = createRealtimeRequestScope(authSignal);
    scope = owned;
    void run(owned);
  };
  document.addEventListener("visibilitychange", sync);
  sync();
  return () => {
    disposed = true;
    document.removeEventListener("visibilitychange", sync);
    stop();
  };
}

// One visible, explicitly selected detail tab requests a fresh authoritative
// hot read. Wake the existing sleeper, or coalesce one follow-up when a
// request is already in flight; never start a parallel fetch or timer.
export function requestVisibleControlRoomRead(visible, wakeRef, resyncRef) {
  if (!visible) return false;
  const wake = wakeRef.current;
  if (typeof wake === "function") {
    resyncRef.current = false;
    wake();
  } else {
    resyncRef.current = true;
  }
  return true;
}
