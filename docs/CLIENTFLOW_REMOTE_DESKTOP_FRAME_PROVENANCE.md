# 69F-I62C — Remote Desktop frame provenance

The Mutter worker can replay its last frame when a static screen produces no
new GStreamer sample. The cache remains available, but its original worker
buffer observation (same-host monotonic nanoseconds and wall time) is retained.
Closing or changing the pipeline clears the cache and its observation.

The capture broker preserves explicit sample provenance; direct capture
backends stamp successful command output. The agent reports new/cached/unknown
and a nonnegative age at the agent. Its legacy captured_at field retains the
original worker observation for known samples. Older or malformed provenance
is unknown, not fresh. Existing frame deduplication and latest-only delivery
continue unchanged. Aggregate telemetry separates new, cached and unknown
samples; a cached, unknown or pre-input sample cannot complete input-to-frame
timing. This is timing correlation, not evidence that input affected pixels.

The browser labels cached frames, shows a lower bound on observation age
without cross-host clock synchronization, and distinguishes legacy receipt age
from capture age. No extra screenshots are requested or stored, no user
content is added to telemetry, and no new control messages or database work
are introduced. The automatic qualification gates remain unchanged: worker
sample observation is not decoded browser content, native RDP login, display
presentation, or a full functional round-trip. No release authority changes.
