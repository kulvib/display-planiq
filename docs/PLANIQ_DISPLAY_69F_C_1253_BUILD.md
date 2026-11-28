# 1253 canonical candidate build preparation

Advance only source identity to ClientFlow 1.4.3 / 1253. This does not
register an approved release or change the runtime catalog. The exact closed
1251 standard, revision 3 registry and immutable 1252 approval are pinned in
both source and handoff gates. The 1252 build identity is retired for new
source and the duplicate-build guard independently checks its original approval.
Historical handoff fixtures remain independently reproducible.

After green exact-source CI, use the existing independent canonical build
and manual approval workflows with actual verified runtime inputs. No invented
candidate hashes, no arbitrary source, no approval before build. The source
gate must not be interpreted as physical recovery proof.

The qualification flag stays off, 1253 remains absent from the live register
until real archive bytes exist, and all three existing packages remain on
Render. The current standard must be promoted only after the actual physical
qualification and verified acceptance. Startup rotation must have its own
reviewed plan, locked database dependencies, immutable bytes and durable
reconciliation. It must not be performed as part of this source-only build.
