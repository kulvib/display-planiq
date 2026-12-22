# 69F-I62F — Livestream browser frame observation

The ordinary detail viewer observes actual requestVideoFrameCallback events
from its existing video element, independent of HLS or WSS delivery. Only a
visible, non-paused, non-seeking element with valid media and display
dimensions can produce a local observation. Two advancing callbacks in the
same geometry establish playback progression; this is not physical display
or source content verification. The browser's observed intrinsic dimensions
take precedence over configured client dimensions for the detail view aspect
ratio, with the existing configured fallback when no observation exists.

Source reset, pause, seek and page visibility invalidate old observations
and callback epochs. Observations are local, bounded, and do not send any
requests, persist screen content or create authorization. Unsupported
browsers retain ordinary playback and the configured aspect ratio.

The actual isolated Chromium fMP4/MSE proof additionally exercises this
same module with generated video and a hidden/resumed lifecycle. It is
synthetic browser regression, not live ClientFlow evidence. The automatic
livestream functional gates remain unchanged until authenticated live
qualification can independently verify the full required behavior.


## I587 — execution observation and bounded browser denial diagnostics

On 1271, the automatic rollback/reinstall cycle completed and the independent
runtime observer reported 29/33 (29/32 ordinary, calendar separate), with
three ordinary browser/media checks and the calendar cycle not observed.
A browser job downloaded its authenticated HLS assets but its completion and
failure submissions returned HTTP 409; later the claim expired. The historic
response did not identify which acceptance condition rejected it.

The shared RD binding must use the existing server-sampled execution observation
clock when called for execution. A deterministic regression reproduces rejection
of a valid durable report committed after the caller's timestamp; read-only
observation retains its exact cutoff. The HLS claim and completion revalidate
the independent visual journal in execution mode, without changing its original
chronology, challenge, exact installation/boot/credential binding or media
contract. Both endpoints retain the original server-owned lease and job
deadline, including validation elapsed time.

Claim, completion and failure denial logs expose only an allowlisted phase
(or unclassified), not request data, token values, raw exception strings,
screen contents or identities. The HTTP responses remain fail-closed and
generic. Retain the three-attempt bound, cooldown, physical proof requirements,
explicit stop, server lock, closed authority and ordinary fallback.
A new exact backend epoch can be observed through the existing automatic
qualification path; do not reset attempts, replay historical receipts as current,
re-arm the completed recovery exercise or loosen any gate. This correction
does not by itself prove the cause of the historical 409 or the missing live
browser receipts and does not change calendar or promotion authority.


### Coordinated admission request cost (I588)

ClientFlow 1.4.21-seq-1271 has a six-second agent HTTP request timeout.
Two native RDP exercises completed independently on 2026-12-22, but
the coordinated endpoint returned HTTP 499 after approximately six seconds.
A successful independent RDP exercise is not simultaneous Livestream proof.

Within each locked coordinated backend request, resolve the exact installation
and evaluate the current authenticated same-boot evidence once. The shared
observation is bound to the session, active transaction, client, runtime commit
and request time; it is discarded on leaving the scope. It is not a cache across
requests, a replacement for credential or proof validation, or a historical
observation. RDP and Livestream capabilities, exact relay ownership, the
independent visual and decoded media journals, release exercise scope,
quiescence, exclusivity and retirement checks still apply. The original journal
timestamp bounds and read-only observation behavior are unchanged.

Server logs record fixed phase names and elapsed milliseconds
(`clientflow_coordinated_phase` including total admission time). Compare with the
HTTP request duration to identify time outside admission.
They contain no credentials, request payloads or client/session identifiers.
The installed client and its timeout are unchanged. Actual latency and the
coordinated PASS must be confirmed again against the deployed runtime; source
optimizations alone do not claim qualification or authorize promotion.
