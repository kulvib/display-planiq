"""Reviewed immutable rollback pairs shared by runtime and offline archive audit.

Keep this module free of runtime and third-party dependencies. Empty sets
are deliberate: no selected rollback source/target pair has been released.
Populate only after review of the exact approved bundle identities.
"""
REVIEWED_LOCAL_PAIRS = frozenset()
REVIEWED_SERVER_PAIRS = frozenset()


def reviewed_pairs():
    return REVIEWED_LOCAL_PAIRS | REVIEWED_SERVER_PAIRS


def transport_for(target_id, retained):
    """A missing or corrupt retained file cannot silently switch the order to Local."""
    return "server" if target_id in retained else "local"


def permits(source, target, transport, retained):
    if transport != transport_for(target["target_release_id"], retained):
        return False
    pair = source["bundle_sha256"], target["bundle_sha256"]
    reviewed = REVIEWED_SERVER_PAIRS if transport == "server" else REVIEWED_LOCAL_PAIRS
    return (source["target_release_sequence"] > target["target_release_sequence"]
            and pair[0] != pair[1] and pair in reviewed)
