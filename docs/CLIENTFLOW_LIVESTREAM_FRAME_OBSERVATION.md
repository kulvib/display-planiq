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
