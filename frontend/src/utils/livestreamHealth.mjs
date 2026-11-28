// Retain livestream_last_error as a historical diagnostic value. Suppress
// an *active* error only after a new running stream AND process are reported.
export function hasActiveLivestreamError(client) {
  if (!String(client?.livestream_last_error ?? "").trim()) return false;
  const status = String(client?.livestream_status ?? "").trim().toLowerCase();
  const process = String(client?.livestream_process_status ?? "").trim().toLowerCase();
  return !(status === "running" && process === "running");
}

// Both Control Room and Administration require an explicit positive health
// observation. Missing or malformed booleans are not evidence of fresh media.
export function isPlayableHlsHealth(health) {
  return health?.has_segments === true && health?.is_stale === false;
}
