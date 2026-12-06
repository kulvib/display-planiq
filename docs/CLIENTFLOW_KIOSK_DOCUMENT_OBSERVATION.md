# 69F-I62J — Kiosk document and paint observation

The existing display runtime's bounded off-thread fullscreen probe also
observes the single actual Chrome page target via loopback CDP. It compares
the committed main document URL to the configured URL locally (including
path, query and fragment using CDP's separate url/urlFragment fields), rejects
error documents and verifies the same
frame and loader before and after a fixed isolated-world observation.
Redirected URLs are not assumed equivalent. Only readiness, visibility,
body presence, positive viewport and first-contentful-paint booleans are
reported. No URL, DOM text, screenshot, cookie or page credentials leave
the probe. No navigation or main-world script is executed by the observer.

The result is bound to the exact running Chrome PID and configuration
revision/URL snapshot, and discarded after process/config changes. The
existing display agent status channel carries the allowlisted observation;
the independent qualification verifier checks current same-boot presence,
fullscreen, desired configuration and post-install freshness before
reporting supporting evidence. Older agents retain the existing contract.
There is no new DB schema, polling network lane or release authority.
First contentful paint is a browser metric, not proof of correct current
physical display pixels; the kiosk content gate remains NOT_OBSERVED.

The test suite exercises malformed CDP, wrong URL, navigation races,
configuration changes and a real isolated headless Chromium page served
from loopback. CI requires Chromium; a local development machine without
Chromium may skip only that actual-browser fixture. Headless regression
does not replace physical Viborg1 acceptance.
