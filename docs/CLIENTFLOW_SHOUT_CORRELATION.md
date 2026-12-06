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
