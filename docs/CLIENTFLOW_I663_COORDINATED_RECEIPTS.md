# I663 · Coordinated browser receipt and Control Room review

## Evidence on 620be73a, 24 December 2026

Two completed physical runs reached restart, browser observation, result delivery and local cleanup. Each had an independent verified RD proof and eight viewer transitions. Both server traces and retired transport intervals revalidated. Neither journal contained a coordinated browser receipt. The middle attempt terminated before absolute expiry. The last aggregate after all three runs was 30 of 33 with zero failed checks. These findings do not establish which check rejected either missing receipt.

## Ordering and isolation

An HLS upload can hold the Client row while a second transaction starts to validate a browser receipt. A timestamp sampled before waiting can precede the publication that becomes visible after the wait. The regression test requires PostgreSQL to report the uploader blocking the receipt. The old cutoff must reject that upload. The writer now samples UTC after the existing Client lock, checks for clock regression and uses that observation for live identity, publication history and receipt creation. Historical RD and browser checks keep the earlier cutoff. The relay retirement, cleanup allowance, absolute expiry, visibility limits and ownership checks stay in force.

A verified RD result commits independently. Record at most one optional receipt and report success only after commit. Never reconstruct a missing browser payload from the viewer trace. Leave attempts, credentials, releases, storage limits and capacity unchanged. No extra production query or per-fragment log is required.

## Reading the next physical run

1. After green PR checks, review the change. After merge and green main checks, deploy both services at the same reviewed revision. Verify the active installation and the new runtime before interpreting a fresh observation.
2. Correlate browser completion with machine_coordinated_browser_recorded or machine_coordinated_browser_pending. The latter reports a fixed stage only. Missing browser data, lock acquisition, clock regression, identity, journals, relay interval, browser shape and timing, media chronology, upload cutoff, insertion, completion authority and commit are distinct checks. A failed stage leaves the independent RD journal intact. Do not retry a submission, reset attempts or restart the host for evidence.
3. Require an authenticated v2 browser receipt with the exact current RD epoch, both hidden intervals, the original three-minute deadline and restart. Revalidate the latest private Control Room result for that same deployment, boot, runtime, release, RD credential and session. The two measured reads and advancing manifest must fit the resumed viewer's generation and interval. Require the exact asset, projection digests, same document and both renderings of all five domains. Reject cross-session joins and duplicate candidates. Never scan backwards for a convenient result.
4. Require the independent Releases evidence and the full set of live prerequisites. The paired evaluation can reach review_ready only. Review actual functional equivalence to the trusted operator path before changing either acceptance rule. The isolated browser and the private projection do not establish a signed ordinary operator session. They grant no PASS, deployment or promotion. Calendar still requires a scheduled cross-day sleep, wake, reboot and restored kiosk on the current installation and credential. Report counts for the current runtime only.
