"""Reviewed immutable rollback pairs shared by runtime and offline archive audit.

Keep this module free of runtime and third-party dependencies. Empty sets
are deliberate: no selected rollback source/target pair has been released.
Populate only after review of the exact approved bundle identities.
"""
REVIEWED_LOCAL_PAIRS = frozenset()
REVIEWED_SERVER_PAIRS = frozenset()


def reviewed_pairs():
    return REVIEWED_LOCAL_PAIRS | REVIEWED_SERVER_PAIRS
