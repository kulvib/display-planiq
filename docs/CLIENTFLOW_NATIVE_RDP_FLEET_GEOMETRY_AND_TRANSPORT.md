# 69F-I62L — Native RDP fleet geometry and transport evidence

The former client-ID-3 initial framebuffer size exception is replaced by an
optional hint from the selected client's already-authorized display status.
Both parent and iframe bind the hint to the exact client ID. The iframe
accepts only positive integer dimensions up to 8192 and 32 Mi pixels;
this is a conservative allocation policy, not a FreeRDP protocol limit.
Missing or invalid hints leave normal RDP negotiation intact. No physical
GNOME display mode is changed. The actual canvas and CSS scaling remain
separate from the physical display dimensions.

The existing authenticated managed native RDP tunnel obtains the closed
installation identity before dispatch and records at most one content-free
server-owned receipt after both opaque relay directions actually forwarded
bytes, on its existing periodic watcher. Both browser and agent admission
are revalidated. The journal binds the tunnel, request, operator session,
credential, server commit, boot and exact installation, with no new schema
or packet parsing. The public agent event endpoint cannot mint this proof.
The independent reader exposes only supporting evidence: encrypted
traffic cannot prove GNOME login, remote input, or rendered pixels.

Tests cover multiple client IDs, invalid/absent geometry, actual startup
argument construction, stale/forged receipts and bounded single receipt
recording. This is not a physical 100-client or login qualification.
