# 69F-I62G — Shout out request/receipt correlation

The ordinary operator Shout out action retains its existing UI, message and
duration. The broker binds one pending request to the exact authenticated
control connection and a server-generated random ID. New agents advertise
correlation in agent_ready and echo the request ID after the local fullscreen
mapping receipt. The broker ignores expired, duplicate, wrong-channel,
input-lane and mismatched acknowledgments and revalidates the operator
session before forwarding. The browser independently matches its request ID
when the server advertises correlation. A failed send cannot release an
ambiguous legacy request: the old response must drain or the control channel
must be replaced. Older agents still support the existing operator action
but cannot supply a verified fullscreen receipt. Older servers continue to
support the legacy browser flow. No message text is persisted or echoed
in the receipt; no autonomous shout, synthetic physical acceptance or new
release authority is introduced.

This establishes correlated mapping acknowledgment, not full visible pixel
content, duration, restoration, durable installation-bound qualification or
the complete shout_out_round_trip release gate. Tests exercise correlation,
legacy expiry and the real routing boundary.

## Overlay lifecycle

The GTK child checks mapped fullscreen throughout its requested monotonic
dwell interval and exits successfully only after observing that the overlay
and label are unmapped. Early close, loss of fullscreen and nonzero process
exit do not complete. The broker owns one exact child/request and serves a
short status RPC; it does not hold its sequential RPC server for the dwell.
The agent waits outside the broker, checks the exact request and duration,
and emits a separate completion on the same live control session. The server
revalidates both operator and agent and the browser matches its own request.
A newer shout supersedes the older observation. There is no auto-shout and
no storage of message text. This verifies sampled GTK mapping and unmapping,
not underlying kiosk pixels or continuous compositor presentation. The
independent qualification gate remains unchanged pending durable complete
physical evidence.

## Durable observation

An ordinary authorized operator request can produce a server-owned, content-free
lifecycle receipt bound to the exact closed installation, server runtime, boot,
credential version and RD session. The same binding must still hold at completion.
The server records the receipt only after correlated mapped and completed messages;
missing or stale observations never affect ordinary operator action. No text or
pixels are persisted and the public agent event endpoint cannot mint this event.
A bounded independent reader exposes only supporting evidence; the physical
shout gate remains NOT_OBSERVED until its remaining requirements are satisfied.
File probe capability admission remains unchanged through the shared binding.
