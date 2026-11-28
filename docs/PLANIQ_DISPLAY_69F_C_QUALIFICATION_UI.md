# Qualification admin integration (draft)

The existing release administration renders a compact one-client qualification
panel only when the explicit backend gate is available. The selected client
must be the current installed target, with complete client and deployment
inventory. Preview performs an on-demand private artifact and client check;
no polling of package hashes. A password-confirmed preparation reserves one
client and exact bundle. Local console readiness is explicitly attested.
The result is pending local arming, not proof of installation or recovery.

The Ubuntu source fixture does not contain bundled runtime Python. The
qualification health guard runs with the existing required Ubuntu system
Python (standard library only), leaving the ordinary bundled runtime and
transaction untouched. A durable parent-directory fsync protects first
creation of the qualification receipt directory. No test fixture or security
assertion has been relaxed.

The integration fixture exercises real persisted deployment/credential/event
bindings, default-closed preparation, wrong hash and local-console denial,
hidden unarmed order, exact arm, activation, continued rollback reporting
after closing the flag, restored installation and bound self-acceptance.
Binary verification is mocked only in this isolated DB fixture; actual
artifact and physical tests remain required.

No production flags, registry, release versions, package bytes or client
state changed. The actual candidate build/registration, production rotation
and physical operator runbook remain separate gates. Never merge a failed CI.
