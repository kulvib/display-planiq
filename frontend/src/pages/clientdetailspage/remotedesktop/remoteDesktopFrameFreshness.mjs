/** Content-free observation age. Network delay is unknown, so this is a lower bound. */
export function frameObservation(message, receivedAt) {
  const age = message?.sample_age_ms;
  const kind = message?.sample_kind;
  const valid = (kind === "new" || kind === "cached") &&
    Number.isSafeInteger(age) && age >= 0;
  return {receivedAt, kind:valid ? kind : "unknown", ageMs:valid ? age : null};
}

export function frameObservationText(observation, now) {
  if (!observation) return "";
  const elapsed = Math.max(0, now - observation.receivedAt);
  if (observation.kind === "unknown") {
    const sec = Math.floor(elapsed / 1000);
    return (sec < 1 ? "frame modtaget nu" : "frame modtaget " + sec + "s siden") +
      " · optagelsestid ukendt";
  }
  const sec = Math.floor((observation.ageMs + elapsed) / 1000);
  return (observation.kind === "cached" ? "cacheframe" : "frame") +
    " · mindst " + sec + "s gammel";
}
