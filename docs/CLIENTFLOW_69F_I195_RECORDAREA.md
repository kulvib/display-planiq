# 69F-I195 — verified alternative Livestream capture candidate

Physical evidence on immutable 1.4.13/1263 (Viborg1): I188 RecordMonitor normal and bounded had zero frames; DMA-BUF five black samples before encoder. I194 RecordArea normal and bounded each delivered eight nonuniform native 2560x1080 samples (sampled luma 16–235); DMA-BUF eight black samples. I187 independently decoded 15 black frames from published local HLS segments. I192 human RD passed login, input, and presentation; LS failed. These are diagnostic observations, not release authorization or proof that arbitrary content is correct.

Use the tested RecordArea method for an unambiguous single unscaled, unrotated monitor, including exact dynamically derived geometry. Preserve existing RecordMonitor for other layouts; do not infer area dimensions for them. Recheck topology during the area pipeline and terminate if changed. Disable automatic DMA-BUF admission; retain the explicit diagnostic path. Existing normal/bounded startup and backoff, native geometry, HLS, permissions, RD, and WSS opt-in stay unchanged. No per-client exception. A legitimate black scene is not a permanent failure criterion.

This source candidate is not a new signed release and not a qualification PASS. Before promotion: full CI; verify actual native content across start/stop, resolution changes, visibility, simultaneous native RD and Shout, multiple clients and resource limits. Scaled, rotated and multi-monitor area paths remain unqualified. The separate automatic RD marker mismatch and LS expected-content challenge still require correction; existing transport-only/frame-progress evidence cannot substitute. No OS change, database reset, new artifact, deployment or installation is authorized by this change.

## I196 — content qualification hardening

The locked browser decodes the actual published media and samples only a detached
64x36 canvas during advancing presentation callbacks. At least three successive
nonuniform observations are required; black/solid media and old metric contracts
are rejected. Only the count, existing geometry and progression metrics return.
The new heartbeat capability distinguishes old clients; no new content job is
admitted from the former capability. This is qualification-only; legitimate
dark/static scenes do not restart ordinary streaming. Nonuniform playback remains
supporting evidence, not proof of the expected scene, until the independent
generation-bound visual challenge is connected. The aggregate gate therefore
remains NOT_OBSERVED for current successful nonuniform receipts.

The existing authenticated Shout probe uses RecordArea for the same unambiguous
single-monitor topology, checks its binding before and after each sample, and
disables automatic DMA-BUF selection after the black-frame evidence. Its exact
random marker, disappearance, timestamp, same-monitor and restoration checks
are unchanged. Ordinary RD capture continues on its existing path and cannot
reuse the qualification area stream. New physical qualification is required;
I194 did not itself prove the Shout marker or native RDP browser marker.

CI adds actual positive HLS TS/fMP4 fixtures and rejects uniform black and solid
red fixtures, checks legacy/malformed receipts, and verifies that unbound
nonuniform content cannot satisfy the aggregate gate.
