# 1253 private qualification registration

Verified source 1cb6253f75c1098f69f01bd77bc2380a64b922ef, canonical build run 46188835480, approval run 46189519678,
archive run 46189671647, permanent asset 805999789. The approval lock records
the actual approved TAR digest and installer/candidate provenance.

Register the exact forward edge 1252 -> 1253 revision 4 without changing the
closed active edge 1251 -> 1252 revision 3 or the three retained Render packages.
The qualification environment gate remains off. The source checkout for the
already-built candidate is immutable; new main is no longer an unsigned 1253
build source. Preserve the exact pre-registration bytes for historical tests.

No production data, artifacts or environment variables are changed by this PR.
Before opening qualification, reverify live control, dependency inventory,
actual archive bytes, staging capacity and the exact installed source. Use
private staging, not public publication. Require attended physical recovery.
